"""Allocator/validator tests on synthetic bundles (no dataset needed
except for one real-data integration case)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from decision import allocate, validate_plan


def delivery(did, scope, ad, spend, outcomes, sec_num, sec_den):
    oc = None if outcomes is None else {
        "report_id": f"out-{did}", "event": "win", "stage": "outcome",
        "count": outcomes, "reported_on": "2026-01-02", "settles_on": None}
    sec = None if sec_den is None else {
        "report_id": f"sec-{did}", "metric": "bad_rate", "numerator": sec_num,
        "denominator": sec_den, "reported_on": "2026-01-02", "settles_on": None}
    return {
        "delivery": {"delivery_id": did, "scope_id": scope, "ad_id": ad,
                     "delivery_date": "2026-01-01", "spend_usd": spend},
        "ad": {"ad_id": ad, "campaign_id": "camp_1", "ad_source": "campaign"},
        "outcomes_latest": [oc] if oc else [],
        "secondary_latest": [sec] if sec else [],
        "comparisons": [], "video_segments": [], "media": {},
    }


def bundle(scopes, budget=100.0, objective="cost_per_outcome", operator="<=", limit=10.0):
    return {
        "case_id": "case_test", "as_of": "2026-01-03",
        "request": {"case_id": "case_test", "campaign_id": "camp_1", "as_of": "2026-01-03",
                    "budget_usd": budget, "objective": objective, "success_event": "win",
                    "outcome_value_usd": 20.0, "incentive_cost_usd": None,
                    "secondary_metric": "bad_rate", "secondary_operator": operator,
                    "secondary_limit_pct": limit},
        "brief": None,
        "scopes": scopes,
    }


def scope_entry(sid, cap, deliveries, limits=None, eligible=1):
    return {"scope": {"scope_id": sid, "eligible": eligible, "max_spend_usd": cap},
            "deliveries": deliveries, "ad_limits": limits or []}


class TestAllocatorRules(unittest.TestCase):
    def test_cheaper_failing_secondary_is_skipped(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 25, 5, 20),    # cpo 2, sec 25% fails
            delivery("d2", "s1", "ad_b", 60, 20, 1, 20),    # cpo 3, sec 5% passes
        ])])
        plan = allocate(b)
        self.assertEqual([(a["ad_variant_id"], a["allocation_usd"]) for a in plan["allocations"]],
                         [("ad_b", 80.0)])
        self.assertEqual(validate_plan(b, plan), [])

    def test_pending_secondary_never_funded_and_never_zero(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 25, None, 20),  # pending secondary row
        ])])
        plan = allocate(b)
        self.assertEqual(plan["allocations"], [])
        self.assertEqual(plan["unallocated_budget_usd"], 100.0)
        sec = plan["decision_metrics"][0]["secondary"]
        self.assertIsNone(sec["value"])
        self.assertEqual(sec["status"], "pending")
        self.assertIsNone(sec["meets_limit"])

    def test_ad_limit_caps_before_scope_cap(self):
        limits = [{"limit_id": "lim1", "ad_id": "ad_a", "scope_id": "s1",
                   "max_spend_usd": 30.0, "remaining_capacity": None,
                   "effective_on": "2026-01-01", "reported_on": "2026-01-01"}]
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 25, 1, 20),
            delivery("d2", "s1", "ad_b", 60, 20, 1, 20),
        ], limits=limits)])
        plan = allocate(b)
        got = {(a["ad_variant_id"], a["allocation_usd"]) for a in plan["allocations"]}
        self.assertEqual(got, {("ad_a", 30.0), ("ad_b", 50.0)})  # scope total 80

    def test_scope_cap_zero_and_ineligible_excluded(self):
        b = bundle([
            scope_entry("s1", 0.0, [delivery("d1", "s1", "ad_a", 50, 25, 1, 20)]),
            scope_entry("s2", 80.0, [delivery("d2", "s2", "ad_a", 50, 25, 1, 20)], eligible=0),
        ])
        plan = allocate(b)
        self.assertEqual(plan["allocations"], [])

    def test_peer_ad_never_funded(self):
        d = delivery("d1", "s1", "ad_peer", 50, 25, 1, 20)
        d["ad"] = {"ad_id": "ad_peer", "campaign_id": "camp_other", "ad_source": "peer"}
        b = bundle([scope_entry("s1", 80.0, [d])])
        plan = allocate(b)
        self.assertEqual(plan["allocations"], [])
        self.assertIn("not_client_campaign_ad", plan["candidates"][0]["rejection_reasons"])

    def test_net_value_ranking_and_negative_excluded(self):
        b = bundle([scope_entry("s1", 90.0, [
            delivery("d1", "s1", "ad_a", 50, 25, 1, 20),   # net 25*20-50=450, per$ 9
            delivery("d2", "s1", "ad_b", 40, 2, 1, 20),    # net 0 -> excluded
        ])], budget=200.0, objective="net_value")
        plan = allocate(b)
        self.assertEqual([(a["ad_variant_id"], a["allocation_usd"]) for a in plan["allocations"]],
                         [("ad_a", 90.0)])
        self.assertEqual(plan["decision_metrics"][0]["primary"]["value"], 450.0)

    def test_validator_catches_overspend_and_bad_metrics(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 25, 1, 20),
        ])])
        plan = allocate(b)
        bad = {"allocations": [{"ad_variant_id": "ad_a", "scope": {"scope_id": "s1"},
                                "allocation_usd": 999.0}],
               "unallocated_budget_usd": 0.0,
               "decision_metrics": plan["decision_metrics"]}
        errors = validate_plan(b, bad)
        self.assertTrue(any("budget does not reconcile" in e for e in errors))
        self.assertTrue(any("exceed cap" in e for e in errors))

    def test_validator_evidence_refs_must_be_retrieved(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 25, 1, 20),
        ])])
        plan = allocate(b)
        errors = validate_plan(b, plan, evidence_refs=[{"source_id": "out-d1"},
                                                        {"source_id": "made-up_99"}])
        self.assertTrue(any("made-up_99" in e for e in errors))
        self.assertEqual(validate_plan(b, plan, evidence_refs=[{"source_id": "out-d1"}]), [])


class TestNetRegimesAndStatuses(unittest.TestCase):
    def test_question_terms_regime_a(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 10, 1, 20),
            delivery("d2", "s1", "ad_b", 50, 10, 1, 20),
        ])], budget=125.0, objective="net_value")
        b["request"]["outcome_value_usd"] = None
        b["request"]["question"] = (
            "The signed contribution terms published and effective on 2026-01-01 are "
            "$22 per qualifying unit for ad_a and $25 per qualifying unit for ad_b.")
        plan = allocate(b)
        # ad_b net 250-50=200 ($4/$) beats ad_a 220-50=170; scope cap 80 shared.
        self.assertEqual([(a["ad_variant_id"], a["allocation_usd"]) for a in plan["allocations"]],
                         [("ad_b", 80.0)])
        self.assertEqual(validate_plan(b, plan), [])

    def test_question_terms_not_yet_effective(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 10, 1, 20),
        ])], objective="net_value")
        b["request"]["outcome_value_usd"] = None
        b["request"]["question"] = (
            "effective on 2026-02-01 are $22 per qualifying unit for ad_a.")
        plan = allocate(b)
        self.assertEqual(plan["allocations"], [])

    def test_reservation_projection_regime_b_at_most_one(self):
        def lim(ad, contrib):
            return {"limit_id": f"lim-{ad}", "ad_id": ad, "scope_id": "s1",
                    "max_spend_usd": 100.0, "remaining_capacity": None,
                    "effective_on": "2026-01-01", "reported_on": "2026-01-01",
                    "reason": f"Signed terms for this full $100 booking. Contribution is "
                              f"${contrib} per qualifying order, before incentive."}
        b = bundle([scope_entry("s1", 100.0, [
            delivery("d1", "s1", "ad_a", 50, 10, 1, 20),
            delivery("d2", "s1", "ad_b", 50, 10, 1, 20),
        ], limits=[lim("ad_a", "12.00"), lim("ad_b", "8.00")])],
            budget=100.0, objective="net_value")
        b["request"]["outcome_value_usd"] = None
        b["request"]["incentive_cost_usd"] = 2.0
        b["request"]["question"] = (
            "The reservations are full-budget alternatives. Use at most one. "
            "Project whole qualifying outcomes by multiplying its reservation price "
            "by historical outcomes per historical ad dollar and rounding down.")
        plan = allocate(b)
        # projected outcomes = floor(100 * 10/50) = 20 for both.
        # ad_a net = 20*(12-2)-100 = 100; ad_b net = 20*(8-2)-100 = 20.
        self.assertEqual([(a["ad_variant_id"], a["allocation_usd"]) for a in plan["allocations"]],
                         [("ad_a", 100.0)])
        by_ad = {c["ad_variant_id"]: c for c in plan["candidates"]}
        self.assertEqual(by_ad["ad_a"]["primary"]["status"], "projected")
        self.assertEqual(by_ad["ad_a"]["primary"]["value"], 100.0)
        self.assertEqual(by_ad["ad_a"]["projected_outcomes"], 20)
        self.assertEqual(validate_plan(b, plan), [])

    def test_zero_outcomes_status_unavailable(self):
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 0, 1, 20),
        ])])
        plan = allocate(b)
        self.assertEqual(plan["allocations"], [])
        self.assertEqual(plan["decision_metrics"][0]["primary"]["status"], "unavailable")
        self.assertIsNone(plan["decision_metrics"][0]["primary"]["value"])

    def test_pending_component_blocks_funding(self):
        d2 = delivery("d2", "s1", "ad_a", 50, 10, 1, 20)
        d2["outcomes_latest"] = [{"report_id": "out-pend", "event": "win", "stage": "outcome",
                                  "count": None, "reported_on": "2026-01-02",
                                  "settles_on": "2026-01-09"}]
        b = bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 10, 1, 20), d2,
        ])])
        plan = allocate(b)
        self.assertEqual(plan["allocations"], [])
        self.assertIn("primary_pending_component", plan["candidates"][0]["rejection_reasons"])
        self.assertEqual(plan["candidates"][0]["primary"]["status"], "partial_window")


class TestTieBreaks(unittest.TestCase):
    def _tie_bundle(self):
        return bundle([scope_entry("s1", 80.0, [
            delivery("d1", "s1", "ad_a", 50, 10, 4, 20),   # cpo 5, sec 20% -> fails? no, <=10 fails
            delivery("d2", "s1", "ad_b", 50, 10, 1, 20),   # cpo 5, sec 5% passes
            delivery("d3", "s1", "ad_c", 50, 10, 2, 20),   # cpo 5, sec 10% passes at limit
        ])], budget=200.0)

    def test_secondary_headroom_breaks_exact_tie(self):
        # Fix ad_a secondary to pass with less headroom than ad_b.
        b = self._tie_bundle()
        b["scopes"][0]["deliveries"][0]["secondary_latest"][0]["numerator"] = 2  # 10%
        plan = allocate(b)
        # All cpo=5; headroom: ad_b 5pts > ad_a/ad_c 0pts -> ad_b fills scope.
        self.assertEqual([(a["ad_variant_id"], a["allocation_usd"]) for a in plan["allocations"]],
                         [("ad_b", 80.0)])

    def test_tie_preference_overrides_headroom(self):
        b = self._tie_bundle()
        b["scopes"][0]["deliveries"][0]["secondary_latest"][0]["numerator"] = 2
        plan = allocate(b, tie_preferences={("ad_c", "s1")})
        self.assertEqual(plan["allocations"][0]["ad_variant_id"], "ad_c")
        self.assertEqual(validate_plan(b, plan), [])


if __name__ == "__main__":
    unittest.main()
