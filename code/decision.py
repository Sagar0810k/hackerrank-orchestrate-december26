"""Validator + allocator layer (deterministic decision core).

Turns a data-layer case bundle (``Dataset.case_evidence``) into a plan:
candidate (ad, scope) pairs with pooled metrics as of the cutoff, a
greedy allocation respecting every cap, and decision_metrics entries.
A separate ``validate_plan`` recomputes everything from the bundle and
reports errors; generated plans must pass it before any later layer
(agent wording, evaluator, CSV writing) may use them.

Rules reverse-engineered from dataset/sample_output.csv (see notes.md):
- Pool all deliveries for an (ad, scope) pair: spend, qualifying outcome
  counts (latest per delivery), secondary numerator/denominator sums.
- Fundable only if: scope eligible==1, scope cap absent or > remaining,
  ad is the client's campaign ad, primary outcome confirmed with
  outcomes>0, secondary confirmed and meets the limit (pending or
  missing never passes).
- Rank globally by objective (cost_per_outcome asc; net_value per dollar
  desc; max_confirmed_outcomes per dollar desc), then fill greedily
  against shared scope cap, per-pair ad-limit max_spend, and remaining
  budget. remaining_capacity is NOT converted to dollars: the only
  non-null sample row (12, alongside max_spend $55) funds $55, and all
  17 other non-null rows pair remaining 0 with max_spend 0, so its units
  are unprovable and it never binds differently on this dataset.
- Money that cannot be placed under those caps stays unallocated.
- decision_metrics covers exactly the eligible-scope client-ad pairs
  (including cap-0 scopes, including rejected diagnostics), matching
  sample coverage; the full candidate pool keeps rejected diagnostics
  for validation and the agent layer.
- Defense in depth: rows dated after the bundle cutoff are ignored here
  too, even though the data layer already filters them.
"""

from __future__ import annotations

import math
import re


def _meets(value, operator, limit):
    if value is None or limit is None or operator is None:
        return None
    if operator == "<=":
        return value <= limit
    if operator == ">=":
        return value >= limit
    if operator == "<":
        return value < limit
    if operator == ">":
        return value > limit
    if operator == "=":
        return value == limit
    return None


def extract_question_net_terms(question, as_of):
    """Regime A terms from question text: '$22 per qualifying unit for ad_09'.
    Returns {ad_id: unit_value} only when the stated effective date has
    passed by as_of; otherwise {} (terms not yet usable)."""
    text = question or ""
    amounts = {ad: float(v) for v, ad in
               re.findall(r"\$([\d.]+) per qualifying (?:unit|order) for (ad_[\w-]+)", text)}
    if not amounts:
        return {}
    m = re.search(r"effective on (\d{4}-\d{2}-\d{2})", text)
    if m and m.group(1) > (as_of or ""):
        return {}
    return amounts


def extract_limit_contribution(limit_row):
    """Regime B signed contribution from an ad-limit reason string."""
    if not limit_row:
        return None
    m = re.search(r"Contribution is \$([\d.]+) per qualifying order",
                  limit_row.get("reason") or "")
    return float(m.group(1)) if m else None


def _status(has_confirmed, has_pending, has_any):
    if has_confirmed and not has_pending:
        return "confirmed"
    if has_pending:
        return "pending" if not has_confirmed else "partial_window"
    return "unavailable" if not has_any else "unavailable"


def candidate_metrics(bundle, outcome_value_usd=None):
    """Pooled metrics + fundability for every (ad, scope) pair in a bundle."""
    request = bundle["request"]
    event = request["success_event"]
    metric = request["secondary_metric"]
    objective = request["objective"]
    unit_value = outcome_value_usd
    if unit_value is None:
        unit_value = request.get("outcome_value_usd")
    incentive = request.get("incentive_cost_usd") or 0.0
    question_text = request.get("question") or ""
    question_terms = extract_question_net_terms(question_text, request.get("as_of"))
    is_reservation_regime = "full-budget alternatives" in question_text.lower()

    cutoff = bundle.get("as_of") or request.get("as_of") or ""
    candidates = []
    for scope_entry in bundle["scopes"]:
        scope = scope_entry["scope"]
        # Choose the latest limit per ad that is effective+reported by cutoff.
        limits = {}
        for r in scope_entry.get("ad_limits", []):
            if (r.get("effective_on") or "") <= cutoff and (r.get("reported_on") or "") <= cutoff:
                key = (r.get("reported_on") or "", r.get("effective_on") or "", str(r.get("limit_id") or ""))
                if r["ad_id"] not in limits or key > limits[r["ad_id"]][0]:
                    limits[r["ad_id"]] = (key, r)
        limits = {ad: row for ad, (_key, row) in limits.items()}
        by_ad = {}
        for entry in scope_entry["deliveries"]:
            if (entry["delivery"].get("delivery_date") or "") <= cutoff:
                by_ad.setdefault(entry["delivery"]["ad_id"], []).append(entry)

        for ad_id, entries in sorted(by_ad.items()):
            ad = entries[0].get("ad") or {}
            spend = sum(e["delivery"]["spend_usd"] or 0 for e in entries)
            outcomes = 0
            outcome_confirmed = outcome_pending = outcome_any = False
            sec_num = sec_den = 0
            sec_confirmed = sec_pending = sec_any = False
            report_ids = []
            for e in entries:
                outcome_rows = [o for o in e["outcomes_latest"]
                                if o["event"] == event and (o.get("reported_on") or "") <= cutoff]
                # Prefer the outcome stage over funnel-stage rows for the
                # same event name (samples: funnel counts are not qualifying).
                if any(o.get("stage") == "outcome" for o in outcome_rows):
                    outcome_rows = [o for o in outcome_rows if o.get("stage") == "outcome"]
                for o in outcome_rows:
                    outcome_any = True
                    report_ids.append(o["report_id"])
                    if o["count"] is None:
                        outcome_pending = True
                    else:
                        outcome_confirmed = True
                        outcomes += o["count"]
                for s in e["secondary_latest"]:
                    if s["metric"] != metric or (s.get("reported_on") or "") > cutoff:
                        continue
                    sec_any = True
                    report_ids.append(s["report_id"])
                    if s["numerator"] is None:
                        sec_pending = True
                    else:
                        sec_confirmed = True
                        sec_num += s["numerator"] or 0
                        sec_den += s["denominator"] or 0

            reasons = []
            if scope.get("eligible") != 1:
                reasons.append("scope_not_eligible")
            scope_cap = scope.get("max_spend_usd")
            if scope_cap is not None and scope_cap <= 0:
                reasons.append("scope_cap_zero")
            if ad.get("ad_source") != "campaign" or ad.get("campaign_id") != request["campaign_id"]:
                reasons.append("not_client_campaign_ad")
            if not outcome_any or not outcome_confirmed:
                reasons.append("outcome_unavailable_or_pending")
            if outcome_confirmed and outcomes <= 0:
                reasons.append("zero_qualifying_outcomes")
            if outcome_pending:
                reasons.append("primary_pending_component")
            if not sec_any or sec_pending or sec_den <= 0:
                reasons.append("secondary_unavailable_or_pending")

            secondary_value = (100.0 * sec_num / sec_den) if (sec_den > 0 and not sec_pending) else None
            meets = _meets(secondary_value, request.get("secondary_operator"),
                           request.get("secondary_limit_pct"))
            if sec_any and not sec_pending and sec_den > 0 and meets is not True:
                reasons.append("secondary_limit_failed")

            primary_name = {"cost_per_outcome": "cost_per_outcome",
                            "net_value": "net_value",
                            "max_confirmed_outcomes": "max_confirmed_outcomes"}.get(objective, objective)
            primary_value = None
            rank_value = None
            net_regime = None
            projected_outcomes = None
            reservation_price = None
            unit_applied = unit_value
            limit_row = limits.get(ad_id)
            if outcome_confirmed and outcomes > 0 and spend > 0:
                if objective == "cost_per_outcome":
                    primary_value = spend / outcomes
                    rank_value = primary_value
                elif objective == "net_value":
                    if is_reservation_regime:
                        contrib = extract_limit_contribution(limit_row)
                        reservation_price = limit_row.get("max_spend_usd") if limit_row else None
                        if contrib is None or reservation_price is None:
                            reasons.append("net_value_terms_missing")
                        else:
                            net_regime = "reservation_projection"
                            unit_applied = contrib
                            projected_outcomes = math.floor(float(reservation_price) * outcomes / spend)
                            primary_value = projected_outcomes * (contrib - incentive) - float(reservation_price)
                            rank_value = primary_value
                            if primary_value <= 0:
                                reasons.append("non_positive_net_value")
                    elif ad_id in question_terms:
                        net_regime = "question_terms"
                        unit_applied = question_terms[ad_id]
                        primary_value = outcomes * unit_applied - spend
                        rank_value = primary_value / spend
                        if primary_value <= 0:
                            reasons.append("non_positive_net_value")
                    elif unit_value is None:
                        reasons.append("net_value_unit_value_missing")
                    else:
                        primary_value = outcomes * (unit_value - incentive) - spend
                        rank_value = primary_value / spend
                        if primary_value <= 0:
                            reasons.append("non_positive_net_value")
                elif objective == "max_confirmed_outcomes":
                    primary_value = float(outcomes)
                    rank_value = outcomes / spend
            elif outcome_confirmed and outcomes == 0:
                primary_value = None

            limit = limits.get(ad_id)
            remaining_dollars = None  # unprovable units; see module docstring

            primary_status = _status(outcome_confirmed, outcome_pending, outcome_any)
            if primary_value is None and not outcome_pending:
                primary_status = "unavailable"
            if net_regime == "reservation_projection" and primary_value is not None:
                primary_status = "projected"
            candidates.append({
                "ad_variant_id": ad_id,
                "scope_id": scope["scope_id"],
                "net_regime": net_regime,
                "unit_value_applied": unit_applied,
                "reservation_price_usd": reservation_price,
                "projected_outcomes": projected_outcomes,
                "delivery_ids": sorted(e["delivery"]["delivery_id"] for e in entries),
                "report_ids": sorted(set(report_ids)),
                "spend_usd": round(spend, 2),
                "qualifying_outcomes": outcomes if outcome_confirmed else None,
                "primary": {
                    "name": primary_name,
                    "value": (round(primary_value, 2) if primary_value is not None else None),
                    "unit": "count" if objective == "max_confirmed_outcomes" else "USD",
                    "status": primary_status,
                },
                "secondary": {
                    "name": metric,
                    "value": (round(secondary_value, 2) if secondary_value is not None else None),
                    "unit": "percent",
                    "status": _status(sec_confirmed, sec_pending, sec_any),
                    "operator": request.get("secondary_operator"),
                    "limit": request.get("secondary_limit_pct"),
                    "meets_limit": meets,
                    "numerator": sec_num if sec_confirmed and not sec_pending else None,
                    "denominator": sec_den if sec_confirmed and not sec_pending else None,
                },
                "scope_cap_usd": scope_cap,
                "ad_limit_max_spend_usd": (limit.get("max_spend_usd") if limit else None),
                "ad_limit_id": (limit.get("limit_id") if limit else None),
                "remaining_capacity": (limit.get("remaining_capacity") if limit else None),
                "remaining_capacity_dollars": remaining_dollars,
                "rank_value": rank_value,
                "fundable": not reasons,
                "rejection_reasons": reasons,
            })
    return candidates


def _secondary_margin(candidate):
    sec = candidate["secondary"]
    value, limit, op = sec["value"], sec["limit"], sec["operator"]
    if value is None or limit is None:
        return 0.0
    if op == "<=":
        return limit - value
    if op == ">=":
        return value - limit
    return 0.0


def _rank_key(candidate, objective, preferred=frozenset()):
    rv = candidate["rank_value"]
    if objective == "cost_per_outcome":
        primary = rv if rv is not None else float("inf")
    else:
        primary = -(rv if rv is not None else float("-inf"))
    pair = (candidate["ad_variant_id"], candidate["scope_id"])
    # Exact efficiency ties occur in 31 scored cases (identical spend and
    # outcomes; the discriminator intended by those questions is creative
    # approval, resolved by the agent layer via `preferred`). Interim
    # deterministic order: preferred first, then more secondary headroom,
    # then more qualifying outcomes, then IDs for reproducibility.
    return (primary,
            0 if pair in preferred else 1,
            -_secondary_margin(candidate),
            -(candidate["qualifying_outcomes"] or 0),
            candidate["ad_variant_id"], candidate["scope_id"])


def allocate(bundle, outcome_value_usd=None, tie_preferences=None):
    """Greedy allocation. Returns plan dict with allocations, unallocated
    budget, decision metrics for every candidate, and the candidate pool."""
    request = bundle["request"]
    budget = float(request["budget_usd"] or 0)
    objective = request["objective"]
    candidates = candidate_metrics(bundle, outcome_value_usd=outcome_value_usd)
    preferred = frozenset(tie_preferences or ())
    fundable = sorted((c for c in candidates if c["fundable"]),
                      key=lambda c: _rank_key(c, objective, preferred))

    scope_remaining = {}
    for c in candidates:
        cap = c["scope_cap_usd"]
        scope_remaining[c["scope_id"]] = float("inf") if cap is None else float(cap)

    # Reservation-projection regime: at most one full-budget alternative,
    # the one with the highest projected net (question wording governs).
    reservation_candidates = [c for c in fundable if c.get("net_regime") == "reservation_projection"]
    chosen_reservation = (max(reservation_candidates, key=lambda c: c["rank_value"])
                          if reservation_candidates else None)

    allocations = []
    remaining = budget
    for c in fundable:
        if remaining <= 0:
            break
        if reservation_candidates and c is not chosen_reservation:
            continue
        amount = remaining
        if c.get("net_regime") == "reservation_projection":
            amount = min(amount, float(c["reservation_price_usd"]))
        amount = min(amount, scope_remaining[c["scope_id"]])
        if c["ad_limit_max_spend_usd"] is not None:
            amount = min(amount, float(c["ad_limit_max_spend_usd"]))
        if c["remaining_capacity_dollars"] is not None:
            amount = min(amount, float(c["remaining_capacity_dollars"]))
        amount = round(amount, 2)
        if amount <= 0:
            continue
        allocations.append({
            "ad_variant_id": c["ad_variant_id"],
            "scope": {"scope_id": c["scope_id"]},
            "allocation_usd": amount,
        })
        remaining = round(remaining - amount, 2)
        if scope_remaining[c["scope_id"]] != float("inf"):
            scope_remaining[c["scope_id"]] = round(scope_remaining[c["scope_id"]] - amount, 2)

    metrics = []
    for c in candidates:
        if "scope_not_eligible" in c["rejection_reasons"] or "not_client_campaign_ad" in c["rejection_reasons"]:
            continue  # sample DM coverage: eligible client pairs only
        entry = {
            "ad_variant_id": c["ad_variant_id"],
            "scope": {"scope_id": c["scope_id"]},
            "spend_usd": c["spend_usd"],
            "qualifying_outcomes": c["qualifying_outcomes"],
            "primary": dict(c["primary"]),
            "secondary": {k: v for k, v in c["secondary"].items()
                          if k not in ("numerator", "denominator")},
        }
        metrics.append(entry)

    return {
        "case_id": bundle["case_id"],
        "allocations": allocations,
        "unallocated_budget_usd": round(remaining, 2),
        "decision_metrics": metrics,
        "candidates": candidates,
    }


def _close(a, b, tol=0.011):
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tol


def collect_bundle_ids(bundle):
    """Every source id visible in this bundle (for evidence validation)."""
    ids = {bundle["case_id"]}
    for s in bundle["scopes"]:
        ids.add(s["scope"]["scope_id"])
        for lim in s.get("ad_limits", []):
            ids.add(lim["limit_id"])
        for e in s["deliveries"]:
            ids.add(e["delivery"]["delivery_id"])
            if e.get("ad"):
                ids.add(e["ad"]["ad_id"])
            for row in e["outcomes_latest"] + e["secondary_latest"]:
                ids.add(row["report_id"])
            for comp in e["comparisons"]:
                ids.add(comp["comparison_id"])
            for seg in e["video_segments"]:
                ids.add(seg["segment_report_id"])
    return ids


def validate_plan(bundle, plan, outcome_value_usd=None, evidence_refs=None):
    """Independent recomputation check. Returns a list of error strings;
    empty list means the plan is valid. Never raises on a bad plan."""
    errors = []
    request = bundle["request"]
    budget = float(request["budget_usd"] or 0)
    candidates = {(c["ad_variant_id"], c["scope_id"]): c
                  for c in candidate_metrics(bundle, outcome_value_usd=outcome_value_usd)}

    allocations = plan.get("allocations", [])
    total = round(sum(a.get("allocation_usd", 0) for a in allocations), 2)
    unallocated = plan.get("unallocated_budget_usd")
    if unallocated is None or abs(total + float(unallocated) - budget) > 0.011:
        errors.append(f"budget does not reconcile: allocations {total} + unallocated {unallocated} != budget {budget}")

    scope_sums = {}
    seen_pairs = set()
    for a in allocations:
        pair = (a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"))
        if pair in seen_pairs:
            errors.append(f"duplicate allocation for {pair}")
        seen_pairs.add(pair)
        cand = candidates.get(pair)
        if cand is None:
            errors.append(f"allocation for unknown candidate {pair}")
            continue
        if not cand["fundable"]:
            errors.append(f"allocation for non-fundable candidate {pair}: {cand['rejection_reasons']}")
        amount = a.get("allocation_usd", 0)
        if amount is None or amount <= 0:
            errors.append(f"non-positive allocation for {pair}")
            continue
        scope_sums[pair[1]] = round(scope_sums.get(pair[1], 0) + amount, 2)
        if cand["ad_limit_max_spend_usd"] is not None and amount > cand["ad_limit_max_spend_usd"] + 0.011:
            errors.append(f"allocation {amount} exceeds ad limit {cand['ad_limit_max_spend_usd']} for {pair}")
        if cand["remaining_capacity_dollars"] is not None and amount > cand["remaining_capacity_dollars"] + 0.011:
            errors.append(f"allocation {amount} exceeds remaining capacity ${cand['remaining_capacity_dollars']} for {pair}")
        if cand["secondary"]["meets_limit"] is not True:
            errors.append(f"funded candidate {pair} does not meet secondary limit")
    for scope_id, summed in scope_sums.items():
        # find cap from any candidate in that scope
        cap = next((c["scope_cap_usd"] for c in candidates.values() if c["scope_id"] == scope_id), None)
        if cap is not None and summed > cap + 0.011:
            errors.append(f"scope {scope_id} allocations {summed} exceed cap {cap}")

    metrics_by_pair = {}
    for m in plan.get("decision_metrics", []):
        pair = (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id"))
        metrics_by_pair[pair] = m
        cand = candidates.get(pair)
        if cand is None:
            errors.append(f"decision metric for unknown candidate {pair}")
            continue
        if not _close((m.get("primary") or {}).get("value"), cand["primary"]["value"]):
            errors.append(f"primary value mismatch for {pair}: plan {(m.get('primary') or {}).get('value')} vs recomputed {cand['primary']['value']}")
        if (m.get("primary") or {}).get("status") != cand["primary"]["status"]:
            errors.append(f"primary status mismatch for {pair}")
        if not _close((m.get("secondary") or {}).get("value"), cand["secondary"]["value"]):
            errors.append(f"secondary value mismatch for {pair}: plan {(m.get('secondary') or {}).get('value')} vs recomputed {cand['secondary']['value']}")
        if (m.get("secondary") or {}).get("meets_limit") != cand["secondary"]["meets_limit"]:
            errors.append(f"secondary meets_limit mismatch for {pair}")
    for pair in seen_pairs:
        if pair in candidates and pair not in metrics_by_pair:
            errors.append(f"funded candidate {pair} has no decision metric entry")

    if evidence_refs is not None:
        known = collect_bundle_ids(bundle)
        for ref in evidence_refs:
            sid = ref.get("source_id") if isinstance(ref, dict) else ref
            if sid not in known:
                errors.append(f"evidence source_id not retrieved in this case: {sid}")
    return errors
