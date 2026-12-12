#!/usr/bin/env python3
"""Full run entry point.

Generates output.csv (one row per scored request, in request order) by
running the deterministic investigator over every case, and optionally
saves one trace JSON per case. Re-running on the same inputs produces
byte-identical output only when the same --workers value/threading does
not affect ordering (results are always written in request order).

Usage:
    python code/main.py [--output PATH] [--dataset PATH]
                        [--trace-dir PATH] [--limit N] [--workers N]
"""

import argparse
import csv
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import Investigator
from data_layer import Dataset

COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]
JSON_COLUMNS = [
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
]


def _compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def run(dataset_dir, output_path, trace_dir=None, limit=None, workers=1):
    started = time.time()
    ds = Dataset.load(dataset_dir)
    inv = Investigator(ds)
    requests = ds.requests[:limit] if limit else list(ds.requests)

    def one(req):
        row, trace = inv.run_case(req["case_id"])
        return row, trace

    if workers and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(one, requests))
    else:
        results = [one(r) for r in requests]

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(COLUMNS)
        for row, _trace in results:
            cells = {
                "case_id": row["case_id"],
                "unallocated_budget_usd": f"{float(row['unallocated_budget_usd']):g}",
                "rationale": " ".join(str(row["rationale"]).split()),
            }
            for col in JSON_COLUMNS:
                cells[col] = _compact(row[col])
            writer.writerow([cells[c] for c in COLUMNS])

    if trace_dir:
        trace_dir = Path(trace_dir)
        trace_dir.mkdir(parents=True, exist_ok=True)
        for row, trace in results:
            (trace_dir / f"{row['case_id']}.json").write_text(
                json.dumps(trace, ensure_ascii=False, default=str), encoding="utf-8")

    return {
        "rows": len(results),
        "zero_allocation_cases": sum(1 for row, _ in results if not row["allocations_json"]),
        "elapsed_s": round(time.time() - started, 2),
        "output": str(output_path),
    }


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", default=str(root / "dataset"))
    parser.add_argument("--output", default=str(root / "output.csv"))
    parser.add_argument("--trace-dir", default=str(root / "code" / "evaluation" / "traces"))
    parser.add_argument("--limit", type=int, default=None, help="smoke-run first N requests")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    summary = run(args.dataset, args.output, trace_dir=args.trace_dir,
                  limit=args.limit, workers=args.workers)
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
