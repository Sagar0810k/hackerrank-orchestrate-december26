"""Full-run layer tests: main.py output contract + evaluator behavior."""

import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEADER = ("case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,"
          "creative_recommendations_json,comparisons_json,evidence_refs_json,rationale")


def run_main(tmp, limit=10, workers=1):
    out = Path(tmp) / "output.csv"
    traces = Path(tmp) / "traces"
    cmd = [sys.executable, str(ROOT / "code" / "main.py"),
           "--output", str(out), "--trace-dir", str(traces),
           "--limit", str(limit), "--workers", str(workers)]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert res.returncode == 0, res.stderr
    return out, traces


class TestFullRun(unittest.TestCase):
    def test_limit10_contract_and_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, traces = run_main(tmp, limit=10)
            raw = out.read_bytes()
            self.assertNotIn(b"\r", raw)  # LF only
            text = raw.decode("utf-8")
            self.assertTrue(text.startswith(HEADER + "\n"))
            rows = list(csv.DictReader(text.splitlines()))
            self.assertEqual(len(rows), 10)
            for row in rows:
                for col in ("allocations_json", "decision_metrics_json",
                            "creative_recommendations_json", "comparisons_json",
                            "evidence_refs_json"):
                    value = json.loads(row[col])
                    self.assertIsInstance(value, list)
                    self.assertNotIn("\n", row[col])  # compact single-line JSON
                self.assertTrue(row["rationale"].strip())
            self.assertEqual(len(list(traces.glob("*.json"))), 10)

    def test_deterministic_and_workers_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            out1, _ = run_main(tmp, limit=10, workers=1)
            data1 = out1.read_bytes()
            out2, _ = run_main(tmp, limit=10, workers=4)
            self.assertEqual(data1, out2.read_bytes())

    def test_evaluator_flags_missing_rows(self):
        spec = importlib.util.spec_from_file_location(
            "evaluator", ROOT / "code" / "evaluation" / "main.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.path.insert(0, str(ROOT / "code"))
        from data_layer import Dataset
        ds = Dataset.load(ROOT / "dataset")
        with tempfile.TemporaryDirectory() as tmp:
            out, traces = run_main(tmp, limit=10)
            verdicts, stats, _extra = module.evaluate_scored(ds, out, traces)
            self.assertEqual(stats["pass"], 10)
            self.assertEqual(stats["missing_rows"], 490)


if __name__ == "__main__":
    unittest.main()
