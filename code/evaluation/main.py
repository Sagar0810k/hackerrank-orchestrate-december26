#!/usr/bin/env python3
"""Evaluator: independent verdicts for the full scored run + sample accuracy.

Reads the generated output.csv and per-case traces, recomputes every
case from the dataset (evidence/reasoning/decision checks via the same
validators the generator must pass, applied here to the CSV as written),
and writes evaluation.md (one verdict per scored case) and
usage_report.md (model calls/tokens/cost for the run that produced
output.csv; the default investigator is deterministic, so these are 0).

Usage:
    python code/evaluation/main.py [--output PATH] [--traces PATH]
"""

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Investigator
from data_layer import Dataset
from decision import validate_plan, collect_bundle_ids

JSON_COLUMNS = [
    "allocations_json", "decision_metrics_json", "creative_recommendations_json",
    "comparisons_json", "evidence_refs_json",
]


def load_output(output_path):
    rows = {}
    order = []
    with open(output_path, encoding="utf-8", newline="") as fh:
        for raw in csv.DictReader(fh):
            row = dict(raw)
            for col in JSON_COLUMNS:
                row[col] = json.loads(row[col] or "[]")
            row["unallocated_budget_usd"] = float(row["unallocated_budget_usd"])
            rows[row["case_id"]] = row
            order.append(row["case_id"])
    return rows, order


def _check_creative_refs(row, known):
    """Check creative_recommendations ad_variant_id and source_id are in case bundle."""
    reasons = []
    for rec in row.get("creative_recommendations_json") or []:
        ad_id = rec.get("ad_variant_id")
        if ad_id is not None and ad_id not in known:
            reasons.append(f"creative ad_variant_id not in case bundle: {ad_id}")
        sid = rec.get("source_id")
        if sid is not None and sid not in known:
            reasons.append(f"creative source_id not in case bundle: {sid}")
    return reasons


def _check_comparison_refs(row, known):
    """Check comparison IDs are in case bundle for analyzed/proposed status."""
    reasons = []
    for comp in row.get("comparisons_json") or []:
        cid = comp.get("comparison_id")
        if comp.get("status") == "analyzed" and cid not in known:
            reasons.append(f"analyzed comparison_id not in case bundle: {cid}")
        if comp.get("status") == "proposed" and cid is not None:
            reasons.append("proposed comparison must have null comparison_id")
        if "fits_budget" in comp and "estimated_cost_usd" in comp and "available_for_test_usd" in comp:
            expected = comp["estimated_cost_usd"] <= comp["available_for_test_usd"] + 0.011
            if comp["fits_budget"] != expected:
                reasons.append("proposed test fits_budget inconsistent with estimated/available costs")
    return reasons


def _check_rationale(row):
    """Check rationale is not empty."""
    reasons = []
    if not (row.get("rationale") or "").strip():
        reasons.append("rationale is empty")
    return reasons


def evaluate_scored(ds, output_path, trace_dir):
    rows, order = load_output(output_path)
    verdicts = []
    stats = {"pass": 0, "fail": 0, "missing_rows": 0}
    for req in ds.requests:
        cid = req["case_id"]
        bundle = ds.case_evidence(cid)
        reasons = []
        row = rows.get(cid)
        if row is None:
            reasons.append("missing output row")
            stats["missing_rows"] += 1
        else:
            known = collect_bundle_ids(bundle)
            # Independent plan validation (same logic as agent's validate_plan,
            # but called directly from decision module, not via agent.validate_row)
            plan = {
                "allocations": row.get("allocations_json", []),
                "unallocated_budget_usd": row.get("unallocated_budget_usd"),
                "decision_metrics": row.get("decision_metrics_json", []),
            }
            errors = validate_plan(bundle, plan, evidence_refs=row.get("evidence_refs_json") or [])
            reasons.extend(errors)
            # Additional checks that validate_row performed but validate_plan does not:
            reasons.extend(_check_creative_refs(row, known))
            reasons.extend(_check_comparison_refs(row, known))
            reasons.extend(_check_rationale(row))
        trace = None
        trace_path = Path(trace_dir) / f"{cid}.json" if trace_dir else None
        if trace_path is not None and trace_path.is_file():
            trace = json.loads(trace_path.read_text(encoding="utf-8"))
            if len(trace.get("tool_calls", [])) > 8:
                reasons.append(f"tool calls exceed 8: {len(trace['tool_calls'])}")
            if trace.get("errors"):
                reasons.append(f"trace recorded fallback/errors: {trace['errors'][:2]}")
        else:
            reasons.append("missing agent trace")
        verdict = "PASS" if not reasons else "FAIL"
        stats["pass" if verdict == "PASS" else "fail"] += 1
        funded = len(row["allocations_json"]) if row else 0
        verdicts.append({
            "case_id": cid, "verdict": verdict, "reasons": reasons,
            "funded": funded, "tool_calls": len(trace.get("tool_calls", [])) if trace else 0,
        })
    extra = sorted(set(order) - set(rows) | (set(order) - {r["case_id"] for r in ds.requests}))
    return verdicts, stats, extra


def sample_accuracy(ds):
    """Field-by-field structured accuracy on the 37 worked samples."""
    with open(ds.dataset_dir / "sample_output.csv", encoding="utf-8") as fh:
        expected = {r["case_id"]: r for r in csv.DictReader(fh)}
    inv = Investigator(ds)
    order = [r["case_id"] for r in ds.sample_requests_list]
    report = {}
    for label, ids in (("tuning (first 25)", order[:25]), ("holdout (last 12)", order[25:])):
        s = {"cases": 0, "alloc_exact": 0, "metric_entries": 0, "metric_match": 0,
             "creative_presence_match": 0, "comparison_presence_match": 0,
             "comparison_status_id_match": 0, "comparison_expected": 0}
        for cid in ids:
            row, _trace = inv.run_case(cid, sample=True)
            exp = expected[cid]
            s["cases"] += 1
            exp_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                         for a in json.loads(exp["allocations_json"] or "[]")}
            got_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                         for a in row["allocations_json"]}
            if exp_alloc == got_alloc:
                s["alloc_exact"] += 1
            got_metrics = {(m["ad_variant_id"], m["scope"]["scope_id"]): m
                           for m in row["decision_metrics_json"]}
            for em in json.loads(exp["decision_metrics_json"] or "[]"):
                s["metric_entries"] += 1
                gm = got_metrics.get((em["ad_variant_id"], em["scope"]["scope_id"]))
                if gm and gm["primary"]["value"] == em["primary"]["value"] \
                        and gm["primary"]["status"] == em["primary"]["status"] \
                        and gm["secondary"]["value"] == em["secondary"]["value"] \
                        and gm["secondary"]["meets_limit"] == em["secondary"]["meets_limit"]:
                    s["metric_match"] += 1
            exp_creative = json.loads(exp["creative_recommendations_json"] or "[]")
            if bool(exp_creative) == bool(row["creative_recommendations_json"]):
                s["creative_presence_match"] += 1
            exp_comp = json.loads(exp["comparisons_json"] or "[]")
            if bool(exp_comp) == bool(row["comparisons_json"]):
                s["comparison_presence_match"] += 1
            exp_ids = {(c.get("status"), c.get("comparison_id")) for c in exp_comp}
            got_ids = {(c.get("status"), c.get("comparison_id")) for c in row["comparisons_json"]}
            s["comparison_expected"] += len(exp_ids)
            s["comparison_status_id_match"] += len(exp_ids & got_ids)
        report[label] = s
    return report


def usage_report(trace_dir, n_requests):
    calls = tokens_in = tokens_out = 0
    trace_files = sorted(Path(trace_dir).glob("*.json")) if trace_dir else []
    for path in trace_files:
        trace = json.loads(path.read_text(encoding="utf-8"))
        calls += int(trace.get("model_calls", 0))
        tokens_in += int(trace.get("input_tokens", 0))
        tokens_out += int(trace.get("output_tokens", 0))
    total_tokens = tokens_in + tokens_out
    n = max(n_requests, 1)
    cost = 0.0  # deterministic run: no provider calls are made
    lines = [
        "# Usage Report",
        "",
        "Token and cost accounting for the final full-dataset run that produced the submitted `output.csv`.",
        "",
        "| Provider | Model | Model calls | Input tokens | Output tokens | Estimated cost (USD) |",
        "|---|---|---:|---:|---:|---:|",
        f"| none (deterministic investigator) | n/a | {calls} | {tokens_in} | {tokens_out} | {cost:.2f} |",
        "",
        f"- Total model calls: {calls}",
        f"- Total tokens (input + output): {total_tokens}",
        f"- Average tokens per request ({n_requests} requests): {total_tokens / n:.1f}",
        f"- Estimated total cost: ${cost:.2f}",
        f"- Estimated cost per request: ${cost / n:.4f}",
        f"- Trace files counted: {len(trace_files)}",
        "",
        "The default investigator is deterministic stdlib Python: all arithmetic, retrieval, "
        "media hashing/text inspection, and validation run locally with no model provider calls. "
        "If an optional model callable is configured in a future run, its traces must record "
        "provider, model, input/output tokens per call, and this report must be regenerated from them.",
        "",
    ]
    return "\n".join(lines), {"calls": calls, "tokens_in": tokens_in, "tokens_out": tokens_out}


def main(argv=None):
    here = Path(__file__).resolve().parent
    root = here.parent.parent
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", default=str(root / "dataset"))
    parser.add_argument("--output", default=str(root / "output.csv"))
    parser.add_argument("--traces", default=str(here / "traces"))
    parser.add_argument("--out-dir", default=str(here))
    args = parser.parse_args(argv)

    ds = Dataset.load(args.dataset)
    verdicts, stats, extra = evaluate_scored(ds, Path(args.output), Path(args.traces))
    samples = sample_accuracy(ds)
    usage_text, usage = usage_report(Path(args.traces), len(ds.requests))

    digest = hashlib.sha256(Path(args.output).read_bytes()).hexdigest()
    lines = [
        "# Evaluation",
        "",
        "Independent recomputation of the submitted run: for every scored case the evaluator "
        "rebuilds the case bundle as of its cutoff, re-validates budget/caps/eligibility/secondary "
        "limit/metrics/evidence references/creative/comparison references against the CSV as "
        "written, and checks the agent trace (tool calls ≤ 8, errors recorded).",
        "",
        f"- Output file SHA-256: `{digest}`",
        f"- Scored cases: {len(ds.requests)}",
        f"- PASS: {stats['pass']}  FAIL: {stats['fail']}  missing rows: {stats['missing_rows']}"
        + (f"  unexpected rows: {sorted(extra)}" if extra else ""),
        "",
        "## Sample accuracy (37 worked samples, structured fields)",
        "",
    ]
    for label, s in samples.items():
        lines.append(
            f"- {label}: allocations exact {s['alloc_exact']}/{s['cases']}, "
            f"metric entries matched {s['metric_match']}/{s['metric_entries']}, "
            f"creative presence {s['creative_presence_match']}/{s['cases']}, "
            f"comparison presence {s['comparison_presence_match']}/{s['cases']}, "
            f"comparison status+id {s['comparison_status_id_match']}/{s['comparison_expected']}")
    lines += [
        "",
        "Wording of rationale/creative/comparison text is templated from recomputed numbers; "
        "structured fields above are the measured accuracy. Known limits: purely visual "
        "creative discriminators without OCR/vision fall back to text/headroom rules (traced), "
        "and multi-delivery pooling within an (ad, scope) pair has no sample precedent "
        "(10 scored pairs, listed in notes.md decision 22).",
        "",
        "## Per-case verdicts (scored)",
        "",
    ]
    for v in verdicts:
        reason = "; ".join(v["reasons"]) if v["reasons"] else "all checks pass"
        lines.append(f"- {v['case_id']}: {v['verdict']} (funded placements: {v['funded']}, "
                     f"tool calls: {v['tool_calls']}) — {reason}")
    lines.append("")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "evaluation.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "usage_report.md").write_text(usage_text, encoding="utf-8")
    print(json.dumps({"pass": stats["pass"], "fail": stats["fail"],
                      "missing_rows": stats["missing_rows"], "usage": usage}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())