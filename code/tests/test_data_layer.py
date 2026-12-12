"""Data-layer tests. Expected values come from recon over the supplied
dataset and from dataset/sample_output.csv (case_01), not from guesses."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_layer import Dataset, secondary_rate_pct

DATASET = Path(__file__).resolve().parents[2] / "dataset"


class TestLoad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)

    def test_counts(self):
        self.assertEqual(len(self.ds.requests), 500)
        self.assertEqual(len(self.ds.sample_requests_list), 37)
        self.assertEqual(len(self.ds.briefs), 30)
        self.assertEqual(len(self.ds.tables["case_scopes"]), 1239)
        self.assertEqual(len(self.ds.tables["ads"]), 221)

    def test_request_and_brief(self):
        req = self.ds.request("case_01") if "case_01" in {r["case_id"] for r in self.ds.requests} else self.ds.sample_request("case_01")
        self.assertEqual(req["campaign_id"], "campaign_03")
        brief = self.ds.brief(self.ds.sample_request("case_01")["campaign_id"])
        self.assertIn("campaign_03", brief["text"])
        amazon = self.ds.brief("campaign_18")
        self.assertIn("Amazon Grocery", amazon["text"])

    def test_unknown_ids_raise(self):
        with self.assertRaises(KeyError):
            self.ds.request("case_does_not_exist")
        with self.assertRaises(KeyError):
            self.ds.ad("ad_does_not_exist")
        self.assertIsNone(self.ds.latest_outcome("delivery_nope", "anything", "2026-01-01"))


class TestCutoffAndLatest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)

    def test_pending_secondary_is_null_not_zero(self):
        # delivery_04 = Seattle text ad (sample_output case_01 evidence).
        # At as_of 2026-06-05 the latest visible row is the pending one.
        row = self.ds.latest_secondary("delivery_04", "seven_day_uninstall_rate", "2026-06-05")
        self.assertIsNotNone(row)
        self.assertEqual(row["report_id"], "secondary-report_04")
        self.assertIsNone(row["numerator"])
        self.assertEqual(row["settles_on"], "2026-06-08")
        self.assertIsNone(secondary_rate_pct(row))

    def test_settled_secondary_zero_is_measured_zero(self):
        row = self.ds.latest_secondary("delivery_04", "seven_day_uninstall_rate", "2026-06-08")
        self.assertEqual(row["report_id"], "secondary-report_05")
        self.assertEqual(row["numerator"], 0)
        self.assertEqual(secondary_rate_pct(row), 0.0)
        self.assertIsNotNone(secondary_rate_pct(row))

    def test_future_report_never_leaks(self):
        row = self.ds.latest_outcome(
            "delivery_1003", "fulfilled_featured_multipack_order", "2026-12-14")
        self.assertEqual(row["report_id"], "outcome-report_2065")
        self.assertIsNone(row["count"])  # pending row, count unknown at cutoff
        row2 = self.ds.latest_outcome(
            "delivery_1003", "fulfilled_featured_multipack_order", "2026-12-16")
        self.assertEqual(row2["report_id"], "outcome-report_2066")
        self.assertEqual(row2["count"], 22)

    def test_ad_limit_needs_both_dates(self):
        # ad-limit_430: reported 2026-12-17 but effective 2026-12-21.
        limit = self.ds.ad_limit("scope_1017", "ad_50", "2026-12-20")
        self.assertEqual(limit["limit_id"], "ad-limit_429")
        self.assertEqual(limit["max_spend_usd"], 0.0)
        limit2 = self.ds.ad_limit("scope_1017", "ad_50", "2026-12-21")
        self.assertEqual(limit2["limit_id"], "ad-limit_430")

    def test_deliveries_filtered_by_delivery_date(self):
        all_rows = self.ds.deliveries_for_scope("scope_110")
        early = self.ds.deliveries_for_scope("scope_110", "2026-05-26")
        self.assertTrue(all(d["delivery_date"] <= "2026-05-26" for d in early))
        self.assertLessEqual(len(early), len(all_rows))

    def test_rate_helper_edges(self):
        self.assertIsNone(secondary_rate_pct(None))
        self.assertIsNone(secondary_rate_pct({"numerator": 1, "denominator": 0}))
        self.assertIsNone(secondary_rate_pct({"numerator": None, "denominator": 10}))
        self.assertEqual(secondary_rate_pct({"numerator": 3, "denominator": 25}), 12.0)


class TestScopesComparisonsMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)

    def test_eligible_only_equal_one(self):
        for case_id in ("case_01", "case_36"):
            eligible = self.ds.eligible_scopes_for_case(case_id) \
                if case_id in {r["case_id"] for r in self.ds.requests} \
                else [s for s in self.ds.scopes_for_case(case_id) if s.get("eligible") == 1]
            self.assertTrue(all(s.get("eligible") == 1 for s in eligible))

    def test_comparison_cutoff_and_arms(self):
        self.assertIsNone(self.ds.comparison("ab-test_01", "2026-06-02"))
        comp = self.ds.comparison("ab-test_01", "2026-06-05")
        self.assertIsNotNone(comp)
        self.assertEqual(sorted(comp["arms"].keys()), ["arm_01", "arm_02"])

    def test_media_info_existing_and_missing(self):
        info = None
        for ad in self.ds.tables["ads"]:
            cand = self.ds.media_info(ad["media_path"])
            if cand["exists"] and cand["files"]:
                info = cand
                break
        self.assertIsNotNone(info, "expected at least one ad media file under dataset/media/")
        self.assertEqual(len(info["files"][0]["sha256"]), 64)
        again = self.ds.media_info(info["media_path"])
        self.assertEqual(again["files"][0]["sha256"], info["files"][0]["sha256"])
        missing = self.ds.media_info("media/does-not-exist/nope.jpg")
        self.assertFalse(missing["exists"])
        self.assertEqual(missing["missing"], ["media/does-not-exist/nope.jpg"])
        self.assertIsNone(missing["files"][0]["sha256"])

    def test_case_evidence_bundle_case01(self):
        bundle = self.ds.case_evidence("case_01", as_of="2026-06-05")
        self.assertEqual(bundle["case_id"], "case_01")
        self.assertEqual(bundle["as_of"], "2026-06-05")
        self.assertIsNotNone(bundle["brief"])
        self.assertTrue(bundle["scopes"])
        for scope_entry in bundle["scopes"]:
            for d in scope_entry["deliveries"]:
                self.assertLessEqual(d["delivery"]["delivery_date"], "2026-06-05")
                for row in d["outcomes_latest"] + d["secondary_latest"]:
                    self.assertLessEqual(row["reported_on"], "2026-06-05")


class TestEdgeCases(unittest.TestCase):
    """Adversarial cases: each was found by trying to break the layer."""

    @classmethod
    def setUpClass(cls):
        cls.ds = Dataset.load(DATASET)

    def test_no_load_issues_in_real_dataset(self):
        # Duplicates, orphans and missing media would all be recorded here.
        # NULL-case peer scopes are legitimate and must not appear.
        self.assertEqual(self.ds.load_issues, [])

    def test_multiline_media_path_splits_into_existing_files(self):
        info = self.ds.media_info(self.ds.ad("ad_36")["media_path"])
        self.assertEqual(len(info["files"]), 8)
        self.assertTrue(info["exists"])
        self.assertEqual(info["missing"], [])

    def test_media_path_traversal_refused(self):
        info = self.ds.media_file_info("../../code/data_layer.py")
        self.assertFalse(info["exists"])
        self.assertTrue(info["outside_dataset"])
        self.assertIsNone(info["sha256"])

    def test_null_media_path_is_empty_not_missing_file(self):
        info = self.ds.media_info(None)
        self.assertEqual(info["files"], [])
        self.assertFalse(info["exists"])

    def test_numeric_id_tiebreak(self):
        from data_layer import _latest
        rows = [
            {"reported_on": "2026-01-01", "settles_on": None, "report_id": "report_9", "v": 9},
            {"reported_on": "2026-01-01", "settles_on": None, "report_id": "report_10", "v": 10},
        ]
        self.assertEqual(_latest(rows, ("reported_on", "settles_on"), "report_id")["v"], 10)
        rows[0]["settles_on"] = "2026-01-05"  # later settle beats numeric id
        self.assertEqual(_latest(rows, ("reported_on", "settles_on"), "report_id")["v"], 9)

    def test_secondary_window_filter(self):
        row = self.ds.latest_secondary(
            "delivery_04", "seven_day_uninstall_rate", "2026-06-05", window_days=7)
        self.assertEqual(row["report_id"], "secondary-report_04")
        self.assertIsNone(self.ds.latest_secondary(
            "delivery_04", "seven_day_uninstall_rate", "2026-06-05", window_days=999))

    def test_unknown_scope_deliveries_fail_loudly(self):
        with self.assertRaises(KeyError):
            self.ds.deliveries_for_scope("scope_does_not_exist")

    def test_malformed_as_of_rejected(self):
        with self.assertRaises(ValueError):
            self.ds.latest_secondary("delivery_04", "seven_day_uninstall_rate", "2026-13-01")

    def test_sample_flag_uses_sample_row(self):
        bundle = self.ds.case_evidence("case_01", sample=True)
        self.assertEqual(bundle["request"]["campaign_id"], "campaign_03")
        self.assertEqual(float(bundle["request"]["budget_usd"]), 180.0)
        # No case_id exists in both scored and sample files (checked).
        scored = {r["case_id"] for r in self.ds.requests}
        samples = {r["case_id"] for r in self.ds.sample_requests_list}
        self.assertEqual(scored & samples, set())

    def test_peer_scopes_have_null_case_and_are_not_case_scopes(self):
        peer = [s for s in self.ds.tables["case_scopes"] if s["case_id"] is None]
        self.assertTrue(peer)
        self.assertTrue(all(s["eligible"] is None for s in peer))

    def test_comparison_visible_fields_no_future_leak(self):
        comp = self.ds.comparison("ab-test_01", "2026-06-05")
        self.assertTrue(all(r["reported_on"] <= "2026-06-05" for r in comp["rows"]))
        self.assertEqual(comp["arm_ids"], ["arm_01", "arm_02"])


if __name__ == "__main__":
    unittest.main()
