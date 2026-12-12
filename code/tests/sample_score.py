"""Score the deterministic allocator against dataset/sample_output.csv.

Tuning set = first 25 samples in file order; holdout = remaining 12,
reported in aggregate only so its details do not leak into tuning.
Run: python code/tests/sample_score.py
"""

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data_layer import Dataset
from decision import allocate, validate_plan

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"


def close(a, b, tol=0.011):
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tol


def score_split(ds, case_ids, expected, detail):
    stats = {
        "cases": 0, "alloc_exact_cases": 0, "alloc_pairs_total": 0, "alloc_pairs_match": 0,
        "amounts_match": 0, "unallocated_match": 0, "metric_entries": 0,
        "primary_value_match": 0, "primary_status_match": 0,
        "secondary_value_match": 0, "meets_match": 0, "valid_plans": 0,
    }
    failures = []
    for cid in case_ids:
        exp = expected[cid]
        bundle = ds.case_evidence(cid, sample=True)
        plan = allocate(bundle)
        errors = validate_plan(bundle, plan)
        stats["cases"] += 1
        if not errors:
            stats["valid_plans"] += 1
        exp_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                     for a in json.loads(exp["allocations_json"] or "[]")}
        got_alloc = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                     for a in plan["allocations"]}
        if exp_alloc.keys() == got_alloc.keys() and all(
                close(exp_alloc[k], got_alloc[k]) for k in exp_alloc):
            stats["alloc_exact_cases"] += 1
        else:
            if detail:
                failures.append((cid, "alloc", exp_alloc, got_alloc))
        for pair, amt in exp_alloc.items():
            stats["alloc_pairs_total"] += 1
            if pair in got_alloc:
                stats["alloc_pairs_match"] += 1
                if close(amt, got_alloc[pair]):
                    stats["amounts_match"] += 1
        if close(float(exp["unallocated_budget_usd"]), plan["unallocated_budget_usd"]):
            stats["unallocated_match"] += 1
        got_metrics = {(m["ad_variant_id"], m["scope"]["scope_id"]): m
                       for m in plan["decision_metrics"]}
        for em in json.loads(exp["decision_metrics_json"] or "[]"):
            pair = (em["ad_variant_id"], em["scope"]["scope_id"])
            gm = got_metrics.get(pair)
            stats["metric_entries"] += 1
            if gm is None:
                if detail:
                    failures.append((cid, "metric-missing-pair", pair, None))
                continue
            if close(em["primary"]["value"], gm["primary"]["value"]):
                stats["primary_value_match"] += 1
            elif detail:
                failures.append((cid, "primary-value", pair, (em["primary"], gm["primary"])))
            if em["primary"]["status"] == gm["primary"]["status"]:
                stats["primary_status_match"] += 1
            if close(em["secondary"]["value"], gm["secondary"]["value"]):
                stats["secondary_value_match"] += 1
            elif detail:
                failures.append((cid, "secondary-value", pair, (em["secondary"], gm["secondary"])))
            if em["secondary"]["meets_limit"] == gm["secondary"]["meets_limit"]:
                stats["meets_match"] += 1
    return stats, failures


def main():
    ds = Dataset.load(DATASET)
    with open(DATASET / "sample_output.csv", encoding="utf-8") as fh:
        expected = {r["case_id"]: r for r in csv.DictReader(fh)}
    order = [r["case_id"] for r in ds.sample_requests_list]
    tuning, holdout = order[:25], order[25:]
    assert len(holdout) == 12, len(holdout)

    for name, ids, detail in (("TUNING (first 25)", tuning, True), ("HOLDOUT (12, aggregate only)", holdout, False)):
        stats, failures = score_split(ds, ids, expected, detail)
        print(f"\n{name}")
        for k, v in stats.items():
            print(f"  {k}: {v}")
        if stats["cases"]:
            print(f"  alloc_exact_cases_rate: {stats['alloc_exact_cases']}/{stats['cases']}")
        if detail:
            print(f"  tuning failures ({len(failures)}):")
            for f in failures:
                print("   ", f)


if __name__ == "__main__":
    main()
