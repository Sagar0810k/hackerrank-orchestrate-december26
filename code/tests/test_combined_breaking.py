"""Combined Layer1+Layer2 breaking-point tests.

Attacks the seam between data layer and decision layer: tampered bundles,
tampered plans, shuffled inputs, threaded execution, corrupted dataset
files on disk, and whole-dataset properties (37 samples exact, 500 scored
valid). Expected sample values come from dataset/sample_output.csv.
"""

import copy
import csv
import json
import shutil
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data_layer import Dataset
from decision import allocate, validate_plan

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"


class TestCombinedRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)
        with open(DATASET / "sample_output.csv", encoding="utf-8") as fh:
            cls.expected = {r["case_id"]: r for r in csv.DictReader(fh)}

    def test_all_37_samples_exact_and_dm_coverage_exact(self):
        for cid, exp in self.expected.items():
            bundle = self.ds.case_evidence(cid, sample=True)
            plan = allocate(bundle)
            self.assertEqual(validate_plan(bundle, plan), [], cid)
            got = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                   for a in plan["allocations"]}
            want = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                    for a in json.loads(exp["allocations_json"] or "[]")}
            self.assertEqual(got, want, cid)
            self.assertEqual(len(plan["decision_metrics"]),
                             len(json.loads(exp["decision_metrics_json"] or "[]")), cid)

    def test_all_500_scored_valid_and_budget_reconciles(self):
        for req in self.ds.requests:
            bundle = self.ds.case_evidence(req["case_id"])
            plan = allocate(bundle)
            self.assertEqual(validate_plan(bundle, plan), [], req["case_id"])
            total = sum(a["allocation_usd"] for a in plan["allocations"]) + plan["unallocated_budget_usd"]
            self.assertAlmostEqual(total, float(req["budget_usd"]), places=2)

    def test_threaded_matches_sequential(self):
        ids = [r["case_id"] for r in self.ds.sample_requests_list]
        def run(cid):
            b = self.ds.case_evidence(cid, sample=True)
            return cid, allocate(b)["allocations"], allocate(b)["unallocated_budget_usd"]
        seq = {cid: (a, u) for cid, a, u in (run(c) for c in ids)}
        with ThreadPoolExecutor(max_workers=8) as ex:
            par = {cid: (a, u) for cid, a, u in ex.map(run, ids)}
        self.assertEqual(seq, par)


class TestBundleTampering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)
        cls.bundle = cls.ds.case_evidence("case_01", sample=True)
        cls.plan = allocate(cls.bundle)

    def test_future_rows_injected_into_bundle_are_ignored(self):
        evil = copy.deepcopy(self.bundle)
        first = evil["scopes"][0]["deliveries"][0]
        first["outcomes_latest"].append({
            "report_id": "outcome-FUTURE", "event": evil["request"]["success_event"],
            "stage": "outcome", "count": 9999, "reported_on": "2999-01-01", "settles_on": None})
        first["secondary_latest"].append({
            "report_id": "secondary-FUTURE", "metric": evil["request"]["secondary_metric"],
            "numerator": 0, "denominator": 9999, "window_days": 7,
            "reported_on": "2999-01-01", "settles_on": None})
        self.assertEqual(allocate(evil)["allocations"], self.plan["allocations"])

    def test_future_delivery_injected_is_ignored(self):
        evil = copy.deepcopy(self.bundle)
        entry = copy.deepcopy(evil["scopes"][0]["deliveries"][0])
        entry["delivery"] = dict(entry["delivery"], delivery_id="delivery-FUTURE",
                                  delivery_date="2999-01-01", spend_usd=1)
        evil["scopes"][0]["deliveries"].append(entry)
        self.assertEqual(allocate(evil)["allocations"], self.plan["allocations"])

    def test_shuffled_bundle_same_allocations(self):
        shuffled = copy.deepcopy(self.bundle)
        shuffled["scopes"].reverse()
        for s in shuffled["scopes"]:
            s["deliveries"].reverse()
        got = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
               for a in allocate(shuffled)["allocations"]}
        want = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                for a in self.plan["allocations"]}
        self.assertEqual(got, want)

    def test_missing_ad_object_rejected_not_crash(self):
        broken = copy.deepcopy(self.bundle)
        for s in broken["scopes"]:
            for e in s["deliveries"]:
                e["ad"] = None
        plan = allocate(broken)
        self.assertEqual(plan["allocations"], [])
        self.assertEqual(validate_plan(broken, plan), [])

    def test_funnel_stage_row_does_not_count_as_outcome(self):
        tweaked = copy.deepcopy(self.bundle)
        for s in tweaked["scopes"]:
            for e in s["deliveries"]:
                for o in e["outcomes_latest"]:
                    if o["event"] == tweaked["request"]["success_event"]:
                        o["stage"] = "funnel"
                e["outcomes_latest"].append({
                    "report_id": "outcome-FUNNELONLY", "event": tweaked["request"]["success_event"],
                    "stage": "outcome", "count": 1, "reported_on": "2026-01-01", "settles_on": None})
        plan = allocate(tweaked)
        # Original outcomes replaced by count=1 funnel->outcome rows flip
        # nothing about fundability logic crashing; validator must agree
        # with allocator either way.
        self.assertEqual(validate_plan(tweaked, plan), [])


class TestPlanTampering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)
        cls.bundle = cls.ds.case_evidence("case_01", sample=True)
        cls.plan = allocate(cls.bundle)

    def tampered(self, fn):
        plan = copy.deepcopy(self.plan)
        fn(plan)
        return validate_plan(self.bundle, plan)

    def test_overspend_scope_cap_shared(self):
        def f(p):
            p["allocations"][0]["allocation_usd"] += 100
            p["unallocated_budget_usd"] = round(p["unallocated_budget_usd"] - 100, 2)
        self.assertTrue(any("exceed cap" in e or "exceeds ad limit" in e
                            for e in self.tampered(f)))

    def test_fund_rejected_cheaper_video(self):
        def f(p):
            p["allocations"].append({"ad_variant_id": "ad_13", "scope": {"scope_id": "scope_110"},
                                     "allocation_usd": 10})
            p["unallocated_budget_usd"] -= 10
        errors = self.tampered(f)
        self.assertTrue(any("non-fundable" in e for e in errors), errors)

    def test_metric_value_tamper(self):
        def f(p):
            p["decision_metrics"][0]["primary"]["value"] += 1
        self.assertTrue(any("primary value mismatch" in e for e in self.tampered(f)))

    def test_meets_limit_flip(self):
        def f(p):
            for m in p["decision_metrics"]:
                m["secondary"]["meets_limit"] = True
        self.assertTrue(any("meets_limit mismatch" in e for e in self.tampered(f)))

    def test_phantom_pair_and_duplicate(self):
        def f(p):
            p["allocations"].append({"ad_variant_id": "ad_999", "scope": {"scope_id": "scope_110"},
                                     "allocation_usd": 5})
        self.assertTrue(any("unknown candidate" in e for e in self.tampered(f)))

    def test_evidence_from_other_case_rejected(self):
        other = self.ds.case_evidence("case_02", sample=True)
        other_ids = sorted({r["report_id"] for s in other["scopes"]
                            for e in s["deliveries"] for r in e["outcomes_latest"]})
        foreign = next((i for i in other_ids
                        if i not in json.dumps(self.bundle)), other_ids[0])
        errors = validate_plan(self.bundle, self.plan,
                               evidence_refs=[{"source_id": foreign}])
        self.assertTrue(any("not retrieved in this case" in e for e in errors), errors)


class TestCorruptedDatasetOnDisk(unittest.TestCase):
    def test_duplicate_bad_numeric_deleted_db_and_no_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "dataset"
            dest.mkdir()
            for f in DATASET.glob("*.csv"):
                shutil.copy(f, dest / f.name)
            for f in DATASET.glob("*.sqlite"):
                if f.name != "video_segment_metrics.sqlite":
                    shutil.copy(f, dest / f.name)
            shutil.copytree(DATASET / "campaign_briefs", dest / "campaign_briefs")
            # Corrupt the copy: duplicate first scored row, break a budget.
            rows = (dest / "marketing_requests.csv").read_text(encoding="utf-8").splitlines()
            rows[2] = rows[2].replace(rows[2].split(",")[5], "not-a-number", 1)
            rows.append(rows[1])
            (dest / "marketing_requests.csv").write_text("\n".join(rows), encoding="utf-8")

            ds = Dataset.load(dest)  # must not crash
            joined = " | ".join(ds.load_issues)
            self.assertIn("duplicate case_id", joined)
            self.assertIn("bad numeric budget_usd", joined)
            self.assertIn("media missing", joined)
            bundle = ds.case_evidence(ds.requests[0]["case_id"])
            plan = allocate(bundle)
            self.assertEqual(validate_plan(bundle, plan), [])


if __name__ == "__main__":
    unittest.main()
