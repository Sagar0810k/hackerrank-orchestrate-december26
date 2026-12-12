"""Data layer for the Orchestrate campaign agent.

Loads every supplied source once into plain, JSON-serialisable dicts and
indexes them for per-case retrieval. All later layers (allocator, agent
loop, evaluator) read through this interface only.

Cutoff rule (per problem statement): a record is usable for a case only
when its dates are <= the case ``as_of``. Reports use ``reported_on``;
ad limits must satisfy BOTH ``effective_on <= as_of`` and
``reported_on <= as_of``. Deliveries are filtered by ``delivery_date``.

"Latest" rule: among rows for a key with ``reported_on <= as_of`` pick the
greatest ``reported_on``; ties break on ``settles_on`` then the row id.
A latest row whose count/numerator is NULL is pending evidence (value
unknown), which is different from a measured zero. Callers must keep that
distinction: missing/pending -> None, measured zero -> 0.
"""

from __future__ import annotations

import csv
import hashlib
import re
import sqlite3
from datetime import date
from pathlib import Path


def _check_date(value, name="as_of"):
    if isinstance(value, date):
        value = value.isoformat()
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a YYYY-MM-DD string or date, got {type(value).__name__}")
    date.fromisoformat(value)  # raises ValueError on malformed input
    return value


def _float_or_none(value):
    if value is None or value == "":
        return None
    return float(value)


def _id_key(value):
    """Sort key comparing the trailing integer numerically, so
    report_9 < report_10 (plain string sort would invert them)."""
    text = str(value or "")
    m = re.search(r"(\d+)$", text)
    return (text[: m.start()] if m else text, int(m.group(1)) if m else -1, text)


def _latest(rows, date_fields=("reported_on",), id_field=None):
    """Greatest row by (dates..., numeric id). Rows pre-filtered by cutoff."""
    if not rows:
        return None

    def key(row):
        parts = tuple(row.get(f) or "" for f in date_fields)
        return parts + ((_id_key(row.get(id_field)),) if id_field else ())

    return max(rows, key=key)


def secondary_rate_pct(row):
    """Rate in percent from a secondary_reports row, or None if unknowable.

    Denominator 0 or missing numerator -> None (unavailable), never 0.
    A numerator of 0 with a positive denominator is a measured 0.0.
    """
    if row is None:
        return None
    num, den = row.get("numerator"), row.get("denominator")
    if num is None or not den:
        return None
    return 100.0 * num / den


class Dataset:
    """In-memory, read-only view of dataset/. Safe to share across threads
    for reads; each retrieval is a pure function of one case's inputs."""

    def __init__(self, dataset_dir):
        self.dataset_dir = Path(dataset_dir)
        if not self.dataset_dir.is_dir():
            raise FileNotFoundError(f"dataset directory not found: {self.dataset_dir}")
        self._media_cache = {}
        self.load_issues = []  # integrity problems found at load; never silent
        self._load_requests()
        self._load_sqlite()
        self._load_briefs()
        self._build_indexes()
        self._check_integrity()

    @classmethod
    def load(cls, dataset_dir="dataset"):
        return cls(dataset_dir)

    # -- loading ---------------------------------------------------------
    def _read_csv(self, name):
        path = self.dataset_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"required input missing: {path}")
        with path.open(encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def _load_requests(self):
        self.requests = []
        for row in self._read_csv("marketing_requests.csv"):
            row = dict(row)
            for field in ("budget_usd", "outcome_value_usd", "incentive_cost_usd", "secondary_limit_pct"):
                try:
                    row[field] = _float_or_none(row.get(field))
                except ValueError:
                    self.load_issues.append(f"bad numeric {field}={row.get(field)!r} in case {row.get('case_id')}")
                    row[field] = None
            self.requests.append(row)
        # Samples are optional for a scored run: absence is recorded, not fatal.
        # Parse numerics exactly like scored rows so bundles never mix str/float.
        sample_path = self.dataset_dir / "sample_marketing_requests.csv"
        if sample_path.is_file():
            self.sample_requests_list = []
            for row in self._read_csv("sample_marketing_requests.csv"):
                row = dict(row)
                for field in ("budget_usd", "outcome_value_usd", "incentive_cost_usd", "secondary_limit_pct"):
                    try:
                        row[field] = _float_or_none(row.get(field))
                    except ValueError:
                        self.load_issues.append(f"bad numeric {field}={row.get(field)!r} in sample {row.get('case_id')}")
                        row[field] = None
                self.sample_requests_list.append(row)
        else:
            self.sample_requests_list = []
            self.load_issues.append("sample_marketing_requests.csv missing; sample list empty")
        self._request_by_id = {r["case_id"]: r for r in self.requests}
        self._sample_by_id = {r["case_id"]: r for r in self.sample_requests_list}

    def _load_sqlite(self):
        self.tables = {}
        for db_file in sorted(self.dataset_dir.glob("*.sqlite")):
            con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
                for table in tables:
                    self.tables[table] = [dict(r) for r in con.execute(f'SELECT * FROM "{table}"')]
            finally:
                con.close()

    def _load_briefs(self):
        self.briefs = {}
        brief_dir = self.dataset_dir / "campaign_briefs"
        for path in sorted(brief_dir.glob("*.md")):
            raw = path.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                self.load_issues.append(f"brief {path.name} is not valid UTF-8; decoded as latin-1")
                text = raw.decode("latin-1")
            campaign_id = None
            for line in text.splitlines():
                if "Campaign ID" in line and "`" in line:
                    campaign_id = line.split("`")[1].strip()
                    break
            if campaign_id:
                self.briefs[campaign_id] = {"campaign_id": campaign_id, "path": str(path), "text": text}

    def _build_indexes(self):
        t = self.tables
        self._scopes_by_case = {}
        for s in t.get("case_scopes", []):
            self._scopes_by_case.setdefault(s["case_id"], []).append(s)
        self._scope_by_id = {s["scope_id"]: s for s in t.get("case_scopes", [])}
        self._deliveries_by_scope = {}
        for d in t.get("delivery_report", []):
            self._deliveries_by_scope.setdefault(d["scope_id"], []).append(d)
        for rows in self._deliveries_by_scope.values():
            rows.sort(key=lambda r: (r["delivery_date"] or "", r["delivery_id"]))
        self._ad_by_id = {a["ad_id"]: a for a in t.get("ads", [])}
        self._outcomes_by_delivery = {}
        for r in t.get("outcome_reports", []):
            self._outcomes_by_delivery.setdefault(r["delivery_id"], []).append(r)
        self._secondary_by_delivery = {}
        for r in t.get("secondary_reports", []):
            self._secondary_by_delivery.setdefault(r["delivery_id"], []).append(r)
        self._limits_by_scope_ad = {}
        for r in t.get("ad_limits", []):
            self._limits_by_scope_ad.setdefault((r["scope_id"], r["ad_id"]), []).append(r)
        self._ab_by_comparison = {}
        self._ab_by_delivery = {}
        for r in t.get("ab_tests", []):
            self._ab_by_comparison.setdefault(r["comparison_id"], []).append(r)
            self._ab_by_delivery.setdefault(r["delivery_id"], []).append(r)
        self._segments_by_delivery = {}
        for r in t.get("video_segment_metrics", []):
            self._segments_by_delivery.setdefault(r["delivery_id"], []).append(r)
        for rows in self._segments_by_delivery.values():
            rows.sort(key=lambda r: (r["segment_start_ms"], r["segment_report_id"]))

    def _check_integrity(self):
        """Record duplicate primary keys, orphan references, and missing
        media files in load_issues. Real dataset currently yields none of
        the duplicate/orphan issues (asserted by tests)."""
        def dups(label, values):
            seen, reported = set(), set()
            for v in values:
                if v in seen and v not in reported:
                    self.load_issues.append(f"duplicate {label}: {v}")
                    reported.add(v)
                seen.add(v)

        t = self.tables
        dups("case_id", [r["case_id"] for r in self.requests])
        dups("sample case_id", [r["case_id"] for r in self.sample_requests_list])
        dups("scope_id", [s["scope_id"] for s in t.get("case_scopes", [])])
        dups("delivery_id", [d["delivery_id"] for d in t.get("delivery_report", [])])
        dups("ad_id", [a["ad_id"] for a in t.get("ads", [])])
        dups("outcome report_id", [r["report_id"] for r in t.get("outcome_reports", [])])
        dups("secondary report_id", [r["report_id"] for r in t.get("secondary_reports", [])])
        dups("ad limit_id", [r["limit_id"] for r in t.get("ad_limits", [])])
        dups("video segment_report_id", [r["segment_report_id"] for r in t.get("video_segment_metrics", [])])
        for campaign_id, req in [(r["campaign_id"], r) for r in self.requests + self.sample_requests_list]:
            if campaign_id not in self.briefs:
                self.load_issues.append(f"request {req['case_id']} has no brief for {campaign_id}")
        known_cases = set(self._request_by_id) | set(self._sample_by_id)
        for s in t.get("case_scopes", []):
            # case_id NULL scopes are peer/shared scopes (no client case);
            # they exist for benchmark evidence and are never case-funded.
            if s["case_id"] is not None and s["case_id"] not in known_cases:
                self.load_issues.append(f"scope {s['scope_id']} references unknown case {s['case_id']}")
        for d in t.get("delivery_report", []):
            if d["scope_id"] not in self._scope_by_id:
                self.load_issues.append(f"delivery {d['delivery_id']} references unknown scope {d['scope_id']}")
            if d["ad_id"] not in self._ad_by_id:
                self.load_issues.append(f"delivery {d['delivery_id']} references unknown ad {d['ad_id']}")
        known_deliveries = {d["delivery_id"] for d in t.get("delivery_report", [])}
        for label, rows in (("outcome", t.get("outcome_reports", [])), ("secondary", t.get("secondary_reports", [])),
                            ("ab_test", t.get("ab_tests", [])), ("video_segment", t.get("video_segment_metrics", []))):
            for r in rows:
                if r["delivery_id"] not in known_deliveries:
                    self.load_issues.append(f"{label} row references unknown delivery {r['delivery_id']}")
        for r in t.get("ad_limits", []):
            if r["scope_id"] not in self._scope_by_id or r["ad_id"] not in self._ad_by_id:
                self.load_issues.append(f"ad limit {r['limit_id']} references unknown scope/ad")
        for ad in t.get("ads", []):
            for f in self.media_info(ad.get("media_path"))["files"]:
                if not f["exists"]:
                    self.load_issues.append(f"ad {ad['ad_id']} media missing: {f['media_path']}")

    # -- requests and briefs --------------------------------------------
    def request(self, case_id):
        try:
            return self._request_by_id[case_id]
        except KeyError:
            raise KeyError(f"unknown case_id: {case_id}") from None

    def sample_request(self, case_id):
        try:
            return self._sample_by_id[case_id]
        except KeyError:
            raise KeyError(f"unknown sample case_id: {case_id}") from None

    def brief(self, campaign_id):
        try:
            return self.briefs[campaign_id]
        except KeyError:
            raise KeyError(f"no brief for campaign_id: {campaign_id}") from None

    # -- scopes and deliveries ------------------------------------------
    def _resolve_request(self, case_id, sample=False):
        """Scored rows win by default; sample=True forces the sample row.
        No case_id exists in both files in the current dataset (asserted
        by tests), but the precedence is explicit, not accidental."""
        if sample:
            return self.sample_request(case_id)
        if case_id in self._request_by_id:
            return self._request_by_id[case_id]
        return self.sample_request(case_id)

    def scopes_for_case(self, case_id, sample=False):
        self._resolve_request(case_id, sample=sample)
        return list(self._scopes_by_case.get(case_id, []))

    def eligible_scopes_for_case(self, case_id, sample=False):
        """Only scope.eligible == 1 is fundable. NULL/0 are both excluded
        here, but the raw value stays available via scopes_for_case."""
        return [s for s in self.scopes_for_case(case_id, sample=sample) if s.get("eligible") == 1]

    def scope(self, scope_id):
        try:
            return self._scope_by_id[scope_id]
        except KeyError:
            raise KeyError(f"unknown scope_id: {scope_id}") from None

    def deliveries_for_scope(self, scope_id, as_of=None):
        self.scope(scope_id)  # unknown scope is a caller bug: fail loudly
        rows = self._deliveries_by_scope.get(scope_id, [])
        if as_of is not None:
            cutoff = _check_date(as_of)
            rows = [d for d in rows if (d["delivery_date"] or "") <= cutoff]
        return list(rows)

    def deliveries_for_case(self, case_id, as_of=None, sample=False):
        out = []
        for scope in self.scopes_for_case(case_id, sample=sample):
            out.extend(self.deliveries_for_scope(scope["scope_id"], as_of))
        return out

    def ad(self, ad_id):
        try:
            return self._ad_by_id[ad_id]
        except KeyError:
            raise KeyError(f"unknown ad_id: {ad_id}") from None

    # -- latest-report evidence ------------------------------------------
    def latest_outcome(self, delivery_id, event, as_of, stage=None):
        cutoff = _check_date(as_of)
        rows = [r for r in self._outcomes_by_delivery.get(delivery_id, [])
                if r["event"] == event and (stage is None or r["stage"] == stage)
                and (r["reported_on"] or "") <= cutoff]
        return _latest(rows, ("reported_on", "settles_on"), "report_id")

    def latest_secondary(self, delivery_id, metric, as_of, window_days=None):
        cutoff = _check_date(as_of)
        rows = [r for r in self._secondary_by_delivery.get(delivery_id, [])
                if r["metric"] == metric and (r["reported_on"] or "") <= cutoff
                and (window_days is None or r["window_days"] == window_days)]
        return _latest(rows, ("reported_on", "settles_on"), "report_id")

    def latest_outcomes_by_event(self, delivery_id, as_of):
        """Latest row per (event, stage) visible at cutoff, for tool dumps."""
        cutoff = _check_date(as_of)
        groups = {}
        for r in self._outcomes_by_delivery.get(delivery_id, []):
            if (r["reported_on"] or "") <= cutoff:
                groups.setdefault((r["event"], r["stage"]), []).append(r)
        return [_latest(rows, ("reported_on", "settles_on"), "report_id") for rows in groups.values()]

    def latest_secondary_by_metric(self, delivery_id, as_of):
        cutoff = _check_date(as_of)
        groups = {}
        for r in self._secondary_by_delivery.get(delivery_id, []):
            if (r["reported_on"] or "") <= cutoff:
                groups.setdefault(r["metric"], []).append(r)
        return [_latest(rows, ("reported_on", "settles_on"), "report_id") for rows in groups.values()]

    # -- ad limits ---------------------------------------------------------
    def ad_limit(self, scope_id, ad_id, as_of):
        """Latest limit effective AND reported by cutoff, else None."""
        cutoff = _check_date(as_of)
        rows = [r for r in self._limits_by_scope_ad.get((scope_id, ad_id), [])
                if (r["effective_on"] or "") <= cutoff and (r["reported_on"] or "") <= cutoff]
        return _latest(rows, ("reported_on", "effective_on"), "limit_id")

    def ad_limits_for_scope(self, scope_id, as_of):
        cutoff = _check_date(as_of)
        out = []
        for (sid, _ad), rows in self._limits_by_scope_ad.items():
            if sid != scope_id:
                continue
            applicable = [r for r in rows
                          if (r["effective_on"] or "") <= cutoff and (r["reported_on"] or "") <= cutoff]
            chosen = _latest(applicable, ("reported_on", "effective_on"), "limit_id")
            if chosen is not None:
                out.append(chosen)
        return out

    # -- A/B tests and video segments ------------------------------------
    def comparison(self, comparison_id, as_of=None):
        rows = self._ab_by_comparison.get(comparison_id, [])
        if as_of is not None:
            cutoff = _check_date(as_of)
            rows = [r for r in rows if (r["reported_on"] or "") <= cutoff]
        if not rows:
            return None
        arms = {}
        for r in rows:
            arms.setdefault(r["arm_id"], []).append(r)
        return {
            "comparison_id": comparison_id,
            "arm_ids": sorted(arms.keys()),
            "reported_on": sorted({r["reported_on"] for r in rows}),
            "arms": {arm: sorted(rs, key=lambda x: x["delivery_id"]) for arm, rs in sorted(arms.items())},
            "rows": rows,
        }

    def comparisons_for_delivery(self, delivery_id, as_of=None):
        rows = self._ab_by_delivery.get(delivery_id, [])
        if as_of is not None:
            cutoff = _check_date(as_of)
            rows = [r for r in rows if (r["reported_on"] or "") <= cutoff]
        ids = sorted({r["comparison_id"] for r in rows})
        return [self.comparison(cid, as_of) for cid in ids]

    def video_segments(self, delivery_id, as_of=None):
        rows = self._segments_by_delivery.get(delivery_id, [])
        if as_of is not None:
            cutoff = _check_date(as_of)
            rows = [r for r in rows if (r["reported_on"] or "") <= cutoff]
        return list(rows)

    # -- media -------------------------------------------------------------
    def media_file_info(self, media_path):
        """One physical file: exists/size/sha256, cached by resolved path.
        Paths resolving outside the dataset directory are refused
        (exists=False, outside_dataset=True) so a stray media_path can
        never make the agent read arbitrary local files."""
        if not media_path:
            return {"media_path": media_path, "path": None, "exists": False,
                    "size_bytes": None, "sha256": None, "outside_dataset": False}
        path = Path(media_path)
        if not path.is_absolute():
            path = self.dataset_dir / path
        key = str(path)
        if key in self._media_cache:
            return self._media_cache[key]
        resolved = path.resolve()
        if not resolved.is_relative_to(self.dataset_dir.resolve()):
            info = {"media_path": media_path, "path": key, "exists": False,
                    "size_bytes": None, "sha256": None, "outside_dataset": True}
        elif resolved.is_file():
            digest = hashlib.sha256()
            with resolved.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 64), b""):
                    digest.update(chunk)
            info = {"media_path": media_path, "path": key, "exists": True,
                    "size_bytes": resolved.stat().st_size, "sha256": digest.hexdigest(),
                    "outside_dataset": False}
        else:
            info = {"media_path": media_path, "path": key, "exists": False,
                    "size_bytes": None, "sha256": None, "outside_dataset": False}
        self._media_cache[key] = info
        return info

    def media_info(self, media_path):
        """All files for an ad's media_path. Some ads list several files
        separated by newlines (e.g. ad_36 has 8 JPGs); splitting them is
        required or they look missing. Physical metadata only — no
        descriptions; creative reading is the investigation layer's job."""
        paths = [p.strip() for p in str(media_path or "").splitlines() if p.strip()]
        files = [self.media_file_info(p) for p in paths]
        return {
            "media_path": media_path,
            "paths": paths,
            "files": files,
            "exists": bool(files) and all(f["exists"] for f in files),
            "missing": [f["media_path"] for f in files if not f["exists"]],
        }

    # -- per-case evidence bundle (tool-layer workhorse) -------------------
    def case_evidence(self, case_id, as_of=None, sample=False):
        """Everything the allocator/investigator needs for one case, already
        cutoff-filtered. Request/as_of default from the request row."""
        request = self._resolve_request(case_id, sample=sample)
        cutoff = _check_date(as_of or request["as_of"])
        scopes = []
        for scope in self.scopes_for_case(case_id, sample=sample):
            deliveries = []
            for d in self.deliveries_for_scope(scope["scope_id"], cutoff):
                deliveries.append({
                    "delivery": d,
                    "ad": self._ad_by_id.get(d["ad_id"]),
                    "media": self.media_info(self._ad_by_id.get(d["ad_id"], {}).get("media_path")),
                    "outcomes_latest": self.latest_outcomes_by_event(d["delivery_id"], cutoff),
                    "secondary_latest": self.latest_secondary_by_metric(d["delivery_id"], cutoff),
                    "comparisons": self.comparisons_for_delivery(d["delivery_id"], cutoff),
                    "video_segments": self.video_segments(d["delivery_id"], cutoff),
                })
            scopes.append({
                "scope": scope,
                "deliveries": deliveries,
                "ad_limits": self.ad_limits_for_scope(scope["scope_id"], cutoff),
            })
        return {
            "case_id": case_id,
            "as_of": cutoff,
            "request": request,
            "brief": self.briefs.get(request["campaign_id"]),
            "scopes": scopes,
        }
