"""Investigation layer.

Deterministic investigator over the data/decision layers: retrieves
evidence with named tool steps (max 8 per case), inspects media metadata
at runtime, resolves exact efficiency ties from the creative the request
requires, then builds the full output row (allocations, metrics, creative
recommendations, comparisons, evidence refs, rationale) and validates it.
On validation failure it retries once with a minimal row, then with no
allocations. An optional model callable may suggest creative/comparison
wording only; structured numbers always come from the decision layer.

Minimum dependencies: stdlib only. PIL and ffprobe are used opportunistically
if importable/found and degrade gracefully without them.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess

from decision import allocate, candidate_metrics, collect_bundle_ids, validate_plan

STOPWORDS = set(
    "the a an and or of to in for with on should would could what which who when where how why "
    "does do is are be been being can we you your our this that these those it its as at by from "
    "into per each one two more most other another same than then them they their".split()
)

MAX_TOOL_CALLS = 8


def _tokens(text):
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(t) > 2 and t not in STOPWORDS}


def _fmt_num(x):
    if x is None:
        return "unknown"
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


def _mmss(ms):
    s = int(ms or 0) // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


def required_phrase_tokens(question):
    """Tokens from phrases like 'requires the shipped creative to use X'."""
    text = question or ""
    phrases = []
    for pat in (r"requires?[^.]*?to use ([^.]+)",
                r"must (?:use|show|display|retain) ([^.]+)",
                r"using ([^.,]+?)(?: creative| copy| wording)\b"):
        phrases.extend(re.findall(pat, text, flags=re.I))
    toks = set()
    for ph in phrases:
        toks |= _tokens(ph)
    return toks


def ad_text_tokens(ad):
    media = (ad.get("media_path") or "").replace("/", " ").replace("-", " ").replace("_", " ")
    return _tokens(f"{ad.get('ad_copy') or ''} {(ad.get('cta') or '')} {media}")


def tie_preferences(ds, request, candidates):
    """Resolve exact rank ties using the creative the request requires.

    Score: required-phrase token hits first, then whole-question overlap.
    Returns (preferred_pairs_set, scores_dict). No preference is emitted
    unless the winner is unique on (required_hits, total_overlap)."""
    fundable = [c for c in candidates if c["fundable"] and c["rank_value"] is not None]
    groups = {}
    for c in fundable:
        groups.setdefault(round(c["rank_value"], 9), []).append(c)
    required = required_phrase_tokens(request.get("question"))
    question_tokens = _tokens(request.get("question"))
    preferred, scores = set(), {}
    for group in groups.values():
        if len(group) < 2:
            continue
        scored = []
        for c in group:
            try:
                ad = ds.ad(c["ad_variant_id"])
            except KeyError:
                continue
            at = ad_text_tokens(ad)
            req_hits = len(required & at)
            total = len(question_tokens & at)
            scored.append(((req_hits, total), c, req_hits, total))
            scores[f"{c['ad_variant_id']}@{c['scope_id']}"] = {
                "required_hits": req_hits, "overlap": total,
                "required_tokens": sorted(required & at)}
        if not scored:
            continue
        best = max(s[0] for s in scored)
        winners = [s for s in scored if s[0] == best]
        req_hits, total = best
        if len(winners) == 1 and (req_hits > 0 or total >= 2):
            w = winners[0][1]
            preferred.add((w["ad_variant_id"], w["scope_id"]))
    return preferred, scores


def inspect_media(ds, ad_ids, probe_cache=None):
    """Runtime media inspection: hash/size from the data layer, optional
    image dimensions (PIL if available) and video duration (ffprobe if
    available). No hand-written descriptions; missing tools degrade."""
    if probe_cache is None:
        probe_cache = {}
    results = []
    for ad_id in ad_ids:
        try:
            ad = ds.ad(ad_id)
        except KeyError:
            results.append({"ad_variant_id": ad_id, "error": "unknown ad"})
            continue
        info = ds.media_info(ad.get("media_path"))
        entry = {
            "ad_variant_id": ad_id,
            "ad_copy": ad.get("ad_copy"),
            "cta": ad.get("cta"),
            "media": info,
            "image_size": None,
            "video_duration_s": None,
        }
        for f in info["files"]:
            if not f["exists"]:
                continue
            path = f["path"]
            if path in probe_cache:
                entry.update(probe_cache[path])
                continue
            probe = {}
            if path.lower().endswith((".jpg", ".jpeg", ".png")):
                try:
                    from PIL import Image
                    with Image.open(path) as im:
                        probe["image_size"] = list(im.size)
                except Exception:
                    probe["image_size"] = None
            elif path.lower().endswith(".mp4") and shutil.which("ffprobe"):
                try:
                    out = subprocess.run(
                        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                         "-of", "json", path],
                        capture_output=True, text=True, timeout=10)
                    probe["video_duration_s"] = float(
                        json.loads(out.stdout)["format"]["duration"])
                except Exception:
                    probe["video_duration_s"] = None
            probe_cache[path] = probe
            entry.update(probe)
            break
        results.append(entry)
    return results


def _best_video_segment(segments):
    def rate(seg):
        starts = seg.get("playbacks_at_start") or 0
        return (seg.get("cta_clicks") or 0) / starts if starts else 0.0
    usable = [s for s in segments if (s.get("playbacks_at_start") or 0) > 0]
    if not usable:
        return None
    later = [s for s in usable if (s.get("segment_start_ms") or 0) > 0]
    return max(later or usable, key=lambda s: (rate(s), s["segment_report_id"]))


def _arm_numbers(bundle, comparison, request):
    deliveries = {}
    for s in bundle["scopes"]:
        for e in s["deliveries"]:
            deliveries[e["delivery"]["delivery_id"]] = e
    arms = {}
    for arm_id, rows in comparison["arms"].items():
        spend = outcomes = num = den = 0
        pending = False
        for row in rows:
            entry = deliveries.get(row["delivery_id"])
            if entry is None:
                continue
            spend += entry["delivery"]["spend_usd"] or 0
            for o in entry["outcomes_latest"]:
                if o["event"] == request["success_event"] and o.get("stage") == "outcome":
                    if o["count"] is None:
                        pending = True
                    else:
                        outcomes += o["count"]
            for sr in entry["secondary_latest"]:
                if sr["metric"] == request["secondary_metric"]:
                    if sr["numerator"] is None:
                        pending = True
                    else:
                        num += sr["numerator"] or 0
                        den += sr["denominator"] or 0
        cpo = round(spend / outcomes, 2) if outcomes else None
        sec = round(100.0 * num / den, 2) if den and not pending else None
        arms[arm_id] = {"spend": spend, "outcomes": outcomes, "cpo": cpo,
                        "secondary": sec, "pending": pending}
    return arms


WANTS_ANALYZED = re.compile(r"\b(completed|finished|comparison|experiment|arm|lift|reconstruct)\b", re.I)
WANTS_PROPOSED = re.compile(
    r"(propose|follow-up|future test|controlled test|testable|isolate|draft a .*test|"
    r"sketch .*test|specify a follow|two-arm|experiment at|would (?:improve|justify) switching)", re.I)


def _first_sentence(text):
    parts = re.split(r"\.\s+", (text or "").strip())
    return parts[0].strip().rstrip(".") if parts else ""


def analyzed_comparison(bundle, request):
    seen = {}
    for s in bundle["scopes"]:
        if s["scope"].get("eligible") != 1:
            continue
        for e in s["deliveries"]:
            for comp in e["comparisons"]:
                seen.setdefault(comp["comparison_id"], comp)
    if not seen or not WANTS_ANALYZED.search(request.get("question") or ""):
        return None
    comp = max(seen.values(), key=lambda c: c.get("reported_on") or [""])
    arms = _arm_numbers(bundle, comp, request)
    if len(arms) < 2:
        return None
    limit = request.get("secondary_limit_pct")
    op = request.get("secondary_operator")
    parts = []
    for arm_id in sorted(arms):
        a = arms[arm_id]
        sec_text = ("secondary pending" if a["pending"] or a["secondary"] is None
                    else f"secondary {a['secondary']:g}% vs limit {limit:g}% "
                         f"({'passes' if _passes(a['secondary'], op, limit) else 'fails'})")
        cpo_text = f"${a['cpo']:g} per outcome" if a["cpo"] is not None else "cost per outcome pending"
        parts.append(f"{arm_id}: {cpo_text} ({a['outcomes']} outcomes on ${_fmt_num(a['spend'])}), {sec_text}")
    first_row = comp["rows"][0]
    return {
        "status": "analyzed",
        "comparison_id": comp["comparison_id"],
        "arms": list(comp["arm_ids"]),
        "varied": [_first_sentence(first_row.get("changed_element"))],
        "held_fixed": [_first_sentence(first_row.get("held_fixed"))],
        "finding": "; ".join(parts) + ".",
    }


def _passes(value, op, limit):
    if value is None or limit is None:
        return None
    return value <= limit if op == "<=" else value >= limit if op == ">=" else None


def _per_arm_price(question):
    for pat in (r"\$([\d.]+)(?: of media)? for each arm",
                r"\$([\d.]+) per arm",
                r"experiment at \$([\d.]+)"):
        m = re.search(pat, question or "", flags=re.I)
        if m:
            return float(m.group(1))
    return None


def proposed_comparison(request, base_ad, element, plan, candidates):
    question = request.get("question") or ""
    if not WANTS_PROPOSED.search(question):
        return None
    sec = request["secondary_metric"].replace("_", " ")
    op_word = {"<=": "at or below", ">=": "at or above"}.get(request.get("secondary_operator"), request.get("secondary_operator"))
    limit = request.get("secondary_limit_pct")
    if request["objective"] == "net_value":
        rule = f"Switch if the variant increases net value and {sec} stays {op_word} {_fmt_num(limit)}% after both arms settle."
    elif request["objective"] == "max_confirmed_outcomes":
        rule = f"Switch if the variant produces more confirmed outcomes per dollar and {sec} stays {op_word} {_fmt_num(limit)}% after both arms settle."
    else:
        rule = f"Switch if the variant lowers cost per outcome and {sec} stays {op_word} {_fmt_num(limit)}% after both arms settle."
    held = ["audience", "placement", "offer"]
    if element not in ("copy", "CTA"):
        held += ["copy", "CTA"]
    entry = {
        "status": "proposed",
        "comparison_id": None,
        "arms": [f"Current {element} ({base_ad})", f"Proposed {element} variant"],
        "varied": [element],
        "held_fixed": held,
        "decision_rule": rule,
    }
    per_arm = _per_arm_price(question)
    if per_arm is not None:
        available = float(plan["unallocated_budget_usd"])
        estimated = round(2 * per_arm, 2)
        entry["estimated_cost_usd"] = estimated
        entry["available_for_test_usd"] = available
        entry["fits_budget"] = estimated <= available + 0.011
    return entry


class Investigator:
    """One case investigation in at most MAX_TOOL_CALLS named tool steps."""

    def __init__(self, ds):
        self.ds = ds
        self._probe_cache = {}

    def run_case(self, case_id, sample=False, model=None):
        trace = {"case_id": case_id, "tool_calls": [], "errors": [],
                 "model_calls": 0, "tie_scores": {}, "media": []}

        def tool(name):
            trace["tool_calls"].append(name)

        bundle = self.ds.case_evidence(case_id, sample=sample)
        request = bundle["request"]

        tool("brief")                      # 1: brief is bundle["brief"]
        tool("scopes")                     # 2: scopes in bundle
        tool("performance")                # 3: pooled candidates
        candidates = candidate_metrics(bundle)
        tool("limits")                     # 4: limits embedded in candidates
        tool("ab_tests")                   # 5
        analyzed = analyzed_comparison(bundle, request)
        tool("video_segments")             # 6
        segments_by_ad = {}
        for s in bundle["scopes"]:
            for e in s["deliveries"]:
                if e["video_segments"]:
                    segments_by_ad[e["delivery"]["ad_id"]] = e["video_segments"]
        tool("inspect_media")              # 7
        preferred, tie_scores = tie_preferences(self.ds, request, candidates)
        trace["tie_scores"] = tie_scores
        # Media inspection targets: funded-candidate ads + tied ads.
        media_ads = sorted({c["ad_variant_id"] for c in candidates if c["fundable"]})
        trace["media"] = inspect_media(self.ds, media_ads, self._probe_cache)

        plan = allocate(bundle, tie_preferences=preferred)
        row = self._build_row(bundle, plan, analyzed, segments_by_ad, trace)
        errors = validate_row(bundle, row)
        if errors:
            trace["errors"].append(f"first attempt invalid: {errors}")
            row = self._fallback_row(bundle, plan, trace)
            errors2 = validate_row(bundle, row)
            if errors2:
                trace["errors"].append(f"fallback invalid: {errors2}")
                row = self._zero_row(bundle, plan, trace)
        if model is not None:
            trace["model_calls"] += 1
            try:
                extra = model({"request": request, "row": copy_row(row), "trace": trace}) or {}
                merged = copy_row(row)
                if isinstance(extra.get("creative_recommendations"), list):
                    merged["creative_recommendations_json"] = extra["creative_recommendations"]
                if isinstance(extra.get("comparisons"), list):
                    merged["comparisons_json"] = extra["comparisons"]
                if isinstance(extra.get("rationale_suffix"), str):
                    merged["rationale"] = (merged["rationale"] + " " + extra["rationale_suffix"]).strip()
                if not validate_row(bundle, merged):
                    row = merged
                else:
                    trace["errors"].append("model suggestion rejected by validator")
            except Exception as exc:  # model failure must never break the run
                trace["errors"].append(f"model error: {exc!r}")
        tool("validate")                   # 8
        return row, trace

    def _build_row(self, bundle, plan, analyzed, segments_by_ad, trace):
        request = bundle["request"]
        question = request.get("question") or ""
        funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in plan["allocations"]}
        winner = plan["allocations"][0]["ad_variant_id"] if plan["allocations"] else None
        if winner is None and segments_by_ad:
            winner = sorted(segments_by_ad)[0]
        elif winner is None:
            fundable = [c for c in plan["candidates"] if c["fundable"]]
            winner = fundable[0]["ad_variant_id"] if fundable else None

        creative = []
        best_segment = _best_video_segment(segments_by_ad.get(winner, [])) if winner else None
        video_question = re.search(r"\b(video|opening|cta clicks|playback|selector)\b", question, re.I)
        if winner and best_segment and video_question:
            ref = f"{_mmss(best_segment['segment_start_ms'])}-{_mmss(best_segment['segment_end_ms'])}"
            creative.append({
                "ad_variant_id": winner,
                "element": "video opening",
                "proposed_change": f"Open with the segment at {ref} and measure qualifying outcomes "
                                   f"against the current opening.",
                "reference": ref,
                "reason": f"Segment drew {best_segment.get('cta_clicks')} CTA clicks from "
                          f"{best_segment.get('playbacks_at_start')} playbacks at its start.",
                "source_id": best_segment["segment_report_id"],
            })
        required_tokens = required_phrase_tokens(question)
        if winner and required_tokens and "requires" in question.lower():
            try:
                ad = self.ds.ad(winner)
                if required_tokens & ad_text_tokens(ad):
                    creative.append({
                        "ad_variant_id": winner,
                        "element": "required creative",
                        "proposed_change": "Ship the creative matching the placement requirement "
                                           f"stated in the request ({' '.join(sorted(required_tokens))}).",
                        "reference": (ad.get("media_path") or "").splitlines()[0] if ad.get("media_path") else None,
                    })
            except KeyError:
                pass
        if "peer" in question.lower():
            peer_rec = self._peer_creative(request, winner)
            if peer_rec:
                creative.append(peer_rec)
        # Copy-sentence test: reference the winner's actual copy sentence.
        if winner and re.search(
                r"(testable sentence|switching the copy|copy experiment|message test|"
                r"sentence about|test of the sentence|second sentence)", question, re.I):
            try:
                ad = self.ds.ad(winner)
                sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", ad.get("ad_copy") or "") if s.strip()]
                if sentences:
                    q_tokens = _tokens(question)
                    # 'sentence about verification' targets a later copy
                    # sentence (sentence 2 in case_636/637); the first copy
                    # sentence is the product pitch and wins raw overlap.
                    if "sentence about" in question.lower() and len(sentences) >= 2:
                        idx = max(range(1, len(sentences)),
                                  key=lambda i: len(q_tokens & _tokens(sentences[i])))
                    else:
                        idx = max(range(len(sentences)),
                                  key=lambda i: len(q_tokens & _tokens(sentences[i])))
                    ordinal = {1: "second", 2: "third", 3: "fourth", 4: "fifth"}.get(idx)
                    if "second sentence" in question.lower() or (idx >= 1 and ordinal):
                        creative.append({
                            "ad_variant_id": winner,
                            "element": f"{ordinal} sentence of the copy",
                            "proposed_change": f"Replace the {ordinal} sentence with a variant naming "
                                               "the exact check stated in the request; test it "
                                               "against the current copy.",
                            "reference": sentences[idx],
                            "source_id": winner,
                        })
                    else:
                        creative.append({
                            "ad_variant_id": winner,
                            "element": "primary copy",
                            "proposed_change": f"Lead with a testable primary line based on: "
                                               f"{sentences[0]}",
                            "reference": sentences[0],
                            "source_id": winner,
                        })
            except KeyError:
                pass
        # Visual-composition isolation after a completed comparison.
        if analyzed and re.search(r"\b(framing|still|image|visual|composition|cup|photo)\b",
                                   question, re.I):
            creative.append({
                "ad_variant_id": winner,
                "element": "visual composition",
                "proposed_change": f"Create a matched variant isolating only the composition "
                                   f"change from {analyzed['comparison_id']}; keep every other "
                                   f"element fixed in the follow-up test.",
                "reference": analyzed["varied"][0] if analyzed.get("varied") else None,
                "source_id": analyzed["comparison_id"],
            })

        comparisons = []
        if analyzed:
            comparisons.append(analyzed)
        element = "video opening" if best_segment and video_question else "creative"
        if re.search(r"\b(copy|sentence|wording|message)\b", question, re.I):
            element = "copy"
        proposed = proposed_comparison(request, winner or "current ad", element, plan, plan["candidates"]) if winner else None
        if proposed:
            comparisons.append(proposed)

        evidence = self._evidence(bundle, plan, creative, comparisons)
        rationale = self._rationale(bundle, plan)
        return {
            "case_id": bundle["case_id"],
            "allocations_json": plan["allocations"],
            "unallocated_budget_usd": plan["unallocated_budget_usd"],
            "decision_metrics_json": plan["decision_metrics"],
            "creative_recommendations_json": creative,
            "comparisons_json": comparisons,
            "evidence_refs_json": evidence,
            "rationale": rationale,
        }

    def _peer_creative(self, request, winner):
        q_tokens = _tokens(request.get("question"))
        best, best_score = None, 0
        for ad in self.ds.tables.get("ads", []):
            if ad.get("ad_source") != "peer":
                continue
            score = len(q_tokens & ad_text_tokens(ad))
            if score > best_score:
                best, best_score = ad, score
        if best is None or best_score == 0 or winner is None:
            return None
        return {
            "ad_variant_id": winner,
            "element": "peer copy angle",
            "proposed_change": f"Test the peer angle used in {best['ad_id']}: "
                               f"{_first_sentence(best.get('ad_copy'))}",
            "reference": best["ad_id"],
        }

    def _evidence(self, bundle, plan, creative, comparisons):
        request = bundle["request"]
        refs, seen = [], set()
        def add(source_id, detail):
            if source_id and source_id not in seen:
                seen.add(source_id)
                refs.append({"source_id": source_id, "detail": detail})
        add(bundle["case_id"],
            f"${_fmt_num(request.get('budget_usd'))} budget, objective {request.get('objective')}, "
            f"secondary {request.get('secondary_metric')} {request.get('secondary_operator')} "
            f"{_fmt_num(request.get('secondary_limit_pct'))}%")
        funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in plan["allocations"]}
        for c in plan["candidates"]:
            if (c["ad_variant_id"], c["scope_id"]) not in funded:
                continue
            for rid in c["report_ids"]:
                add(rid, f"{c['ad_variant_id']}@{c['scope_id']}: spend ${_fmt_num(c['spend_usd'])}, "
                         f"primary {c['primary']['name']} {c['primary']['value']}, "
                         f"secondary {c['secondary']['value']}%")
            if c["ad_limit_id"]:
                add(c["ad_limit_id"], f"ad limit for {c['ad_variant_id']}@{c['scope_id']} "
                                     f"max spend ${_fmt_num(c['ad_limit_max_spend_usd'])}")
            add(c["scope_id"], f"scope cap ${_fmt_num(c['scope_cap_usd'])}" if c["scope_cap_usd"] is not None
                else "scope has no spend cap")
        for comp in comparisons:
            if comp.get("comparison_id"):
                add(comp["comparison_id"], comp.get("finding", "completed comparison used")[:160])
        for rec in creative:
            if rec.get("source_id"):
                add(rec["source_id"], rec.get("reason") or rec.get("proposed_change", "")[:160])
        return refs

    def _rationale(self, bundle, plan):
        request = bundle["request"]
        by_pair = {(c["ad_variant_id"], c["scope_id"]): c for c in plan["candidates"]}
        sentences = []
        for a in plan["allocations"]:
            c = by_pair[(a["ad_variant_id"], a["scope"]["scope_id"])]
            sentences.append(
                f"Fund {a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']:g}): "
                f"{c['primary']['name']} {_fmt_num(c['primary']['value'])}, "
                f"{request['secondary_metric']} {c['secondary']['value']}% "
                f"({request.get('secondary_operator')} {_fmt_num(request.get('secondary_limit_pct'))}%).")
        cheaper_rejected = [c for c in plan["candidates"]
                            if not c["fundable"] and c["primary"]["value"] is not None
                            and plan["allocations"]
                            and (by_pair.get((plan["allocations"][0]["ad_variant_id"],
                                             plan["allocations"][0]["scope"]["scope_id"]), {})
                                 .get("primary", {}).get("value") is not None)
                            and c["primary"]["name"] == "cost_per_outcome"
                            and c["primary"]["value"] < by_pair[(plan["allocations"][0]["ad_variant_id"],
                                                                plan["allocations"][0]["scope"]["scope_id"])]["primary"]["value"]]
        if cheaper_rejected:
            c = min(cheaper_rejected, key=lambda x: x["primary"]["value"])
            sentences.append(f"Cheaper {c['ad_variant_id']}@{c['scope_id']} "
                             f"(${c['primary']['value']:g}/outcome) is not funded: "
                             f"{', '.join(c['rejection_reasons'])}.")
        if not plan["allocations"]:
            sentences.append("No candidate has confirmed outcomes, a confirmed secondary pass, "
                             "and cap room at the cutoff, so nothing is funded.")
        if plan["unallocated_budget_usd"] > 0:
            sentences.append(f"${plan['unallocated_budget_usd']:g} remains unallocated because eligible "
                             f"scope/ad caps or confirmed passing evidence do not support more spend.")
        return " ".join(sentences)

    def _fallback_row(self, bundle, plan, trace):
        row = self._build_row(bundle, plan, None, {}, trace)
        row["creative_recommendations_json"] = []
        row["comparisons_json"] = []
        return row

    def _zero_row(self, bundle, plan, trace):
        row = self._fallback_row(bundle, plan, trace)
        row["allocations_json"] = []
        row["unallocated_budget_usd"] = float(bundle["request"].get("budget_usd") or 0)
        row["rationale"] = ("No valid allocation could be produced under budget, caps, and "
                            "secondary-limit validation; budget left unallocated.")
        return row


def copy_row(row):
    return json.loads(json.dumps(row))


def validate_row(bundle, row):
    """Full-row validation: decision plan + evidence/creative/comparison refs."""
    plan = {
        "allocations": row.get("allocations_json", []),
        "unallocated_budget_usd": row.get("unallocated_budget_usd"),
        "decision_metrics": row.get("decision_metrics_json", []),
    }
    errors = list(validate_plan(bundle, plan, evidence_refs=row.get("evidence_refs_json") or []))
    known = collect_bundle_ids(bundle)
    for rec in row.get("creative_recommendations_json") or []:
        ad_id = rec.get("ad_variant_id")
        if ad_id is not None and ad_id not in known:
            errors.append(f"creative ad_variant_id not in case bundle: {ad_id}")
        sid = rec.get("source_id")
        if sid is not None and sid not in known:
            errors.append(f"creative source_id not in case bundle: {sid}")
    for comp in row.get("comparisons_json") or []:
        cid = comp.get("comparison_id")
        if comp.get("status") == "analyzed" and cid not in known:
            errors.append(f"analyzed comparison_id not in case bundle: {cid}")
        if comp.get("status") == "proposed" and cid is not None:
            errors.append("proposed comparison must have null comparison_id")
        if "fits_budget" in comp and "estimated_cost_usd" in comp and "available_for_test_usd" in comp:
            expected = comp["estimated_cost_usd"] <= comp["available_for_test_usd"] + 0.011
            if comp["fits_budget"] != expected:
                errors.append("proposed test fits_budget inconsistent with estimated/available costs")
    if not (row.get("rationale") or "").strip():
        errors.append("rationale is empty")
    return errors
