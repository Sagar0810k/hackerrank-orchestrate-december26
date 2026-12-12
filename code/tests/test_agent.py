"""Agent-layer tests against real data (samples + designed tie cases)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Investigator, required_phrase_tokens, validate_row
from data_layer import Dataset

DATASET = Path(__file__).resolve().parents[2] / "dataset"


class TestAgentRealCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)
        cls.inv = Investigator(cls.ds)

    def test_case01_analyzed_and_video_creative(self):
        row, trace = self.inv.run_case("case_01", sample=True)
        bundle = self.ds.case_evidence("case_01", sample=True)
        self.assertEqual(validate_row(bundle, row), [])
        statuses = [(c["status"], c.get("comparison_id")) for c in row["comparisons_json"]]
        self.assertIn(("analyzed", "ab-test_01"), statuses)
        self.assertTrue(any(c["ad_variant_id"] == "ad_13" and "video" in c["element"]
                            for c in row["creative_recommendations_json"]))
        self.assertLessEqual(len(trace["tool_calls"]), 8)

    def test_case02_no_creative_or_comparison_spam(self):
        row, _ = self.inv.run_case("case_02", sample=True)
        bundle = self.ds.case_evidence("case_02", sample=True)
        self.assertEqual(validate_row(bundle, row), [])
        self.assertEqual(row["creative_recommendations_json"], [])
        self.assertEqual(row["comparisons_json"], [])

    def test_case32_analyzed_ab_test(self):
        row, _ = self.inv.run_case("case_32", sample=True)
        self.assertTrue(any(c.get("comparison_id") == "ab-test_32"
                            for c in row["comparisons_json"]))

    def test_case34_zero_budget_video_and_proposed(self):
        row, _ = self.inv.run_case("case_34", sample=True)
        self.assertEqual(row["allocations_json"], [])
        self.assertTrue(row["creative_recommendations_json"])
        self.assertTrue(any(c["status"] == "proposed" for c in row["comparisons_json"]))

    def test_all_37_sample_rows_validate_within_tool_budget(self):
        for req in self.ds.sample_requests_list:
            row, trace = self.inv.run_case(req["case_id"], sample=True)
            bundle = self.ds.case_evidence(req["case_id"], sample=True)
            self.assertEqual(validate_row(bundle, row), [], req["case_id"])
            self.assertLessEqual(len(trace["tool_calls"]), 8, req["case_id"])

    def test_copy_sentence_and_visual_triggers(self):
        row30, _ = self.inv.run_case("case_30", sample=True)
        self.assertTrue(any(c["element"] == "primary copy"
                            for c in row30["creative_recommendations_json"]))
        row636, _ = self.inv.run_case("case_636", sample=True)
        self.assertTrue(any(c["element"] == "second sentence of the copy"
                            for c in row636["creative_recommendations_json"]))
        row32, _ = self.inv.run_case("case_32", sample=True)
        self.assertTrue(any(c["element"] == "visual composition"
                            for c in row32["creative_recommendations_json"]))

    def test_tie_case61_required_creative_wins(self):
        row, trace = self.inv.run_case("case_61")
        self.assertIn(("ad_64", "scope_1087"), trace_tie_pairs(trace))
        self.assertTrue(any(a["ad_variant_id"] == "ad_64" for a in row["allocations_json"]))

    def test_tie_case64_filename_phrase_wins(self):
        row, trace = self.inv.run_case("case_64")
        self.assertTrue(any(a["ad_variant_id"] == "ad_132" for a in row["allocations_json"]),
                        trace["tie_scores"])

    def test_model_bad_suggestion_rejected(self):
        def bad_model(ctx):
            return {"creative_recommendations": [
                {"ad_variant_id": "ad_999", "element": "x", "proposed_change": "y"}]}
        row, trace = self.inv.run_case("case_01", sample=True, model=bad_model)
        bundle = self.ds.case_evidence("case_01", sample=True)
        self.assertEqual(validate_row(bundle, row), [])
        self.assertTrue(any("model suggestion rejected" in e for e in trace["errors"]))
        self.assertEqual(trace["model_calls"], 1)

    def test_model_exception_falls_back(self):
        def boom(ctx):
            raise RuntimeError("provider down")
        row, trace = self.inv.run_case("case_01", sample=True, model=boom)
        bundle = self.ds.case_evidence("case_01", sample=True)
        self.assertEqual(validate_row(bundle, row), [])
        self.assertTrue(any("model error" in e for e in trace["errors"]))


def trace_tie_pairs(trace):
    return {(k.split("@")[0], k.split("@")[1]) for k in trace["tie_scores"]}


class TestRequiredPhrase(unittest.TestCase):
    def test_extracts_required_tokens(self):
        toks = required_phrase_tokens(
            "Placement approval requires the shipped creative to use views-without-conversions creative and copy.")
        self.assertTrue({"views", "without", "conversions"} <= toks)


if __name__ == "__main__":
    unittest.main()
