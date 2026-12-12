"""Reconstruct business metrics and audit request-specific economics without allocating."""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP
from pathlib import Path

from data_quality import group, read_csv
from data_relationships import COMPARISON, LIMIT_VERSIONS, SAFE, VIDEO, bootstrap


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "analysis/outputs/business_metrics.json"
CENT = Decimal("0.01")
READ_SCOPES = "SELECT * FROM case_scopes.case_scopes ORDER BY scope_id"
READ_LIMITS = """
SELECT s.case_id, s.region, s.eligible, s.max_spend_usd AS scope_cap_usd, l.*
FROM case_scopes.case_scopes s JOIN ad_limits.ad_limits l ON l.scope_id = s.scope_id
ORDER BY s.case_id, l.scope_id, l.ad_id, l.reported_on, l.limit_id
"""

ALLOCATION_RULES = (
    ("fixed_options_and_bundle", r"three fixed booking options"),
    ("full_budget_exclusive_finance", r"reservations are full-budget alternatives"),
    ("one_indivisible_signed_block", r"no partial blocks"),
    ("one_block_with_dated_unit_terms", r"one more \$[\d.]+ block.*signed contribution terms"),
    ("rollout_then_priced_test", r"media per arm|media for each arm|\$[\d.]+-per-arm minimum|signed test inventory|approved slot quotes|signed New York placement quote|January 31 result deadline"),
    ("explicit_multiple_markets_or_split", r"across (the )?two approved markets|both markets|each approved market|approve the .* and .* bookings|how should we split|reserve the eligible .* and .* inventory|funded .* and .* variants"),
)
FLAGS = {
    "explicit_whole_outcome_projection": r"round(?:ing)? (?:the projected count )?down|project whole qualifying outcomes",
    "rollout_level_secondary": r"apply the \d+% secondary limit to the rollout using its combined",
    "funded_market_secondary": r"cap in every funded market|pass .* on their own",
    "fixed_options_cannot_prorate": r"cannot be prorated",
    "minimum_confirmed_outcomes": r"require at least \d+ confirmed outcomes",
    "direct_reference_delivery": r"\bdelivery_\d+\b",
    "explicit_test_fee": r"one-time \$[\d.]+ setup fee",
    "test_feasibility_review_date": r"can report by January 31|January 31 result deadline|February 25|stated review date",
    "joint_test_after_rollout": r"balance after those rollout allocations|rollout.*before it considers a copy experiment",
    "positive_value_or_withhold": r"leave the budget unallocated if neither offers positive net value",
    "conditional_creative_test": r"only if .*settled.*zero",
    "explicit_zero_cap_or_no_room": r"zero (?:spend )?cap|no spend room|no room to spend",
}
SIGNED_RESERVATION = re.compile(
    r"Signed account finance terms for this full \$([\d.]+) booking\. Contribution is \$([\d.]+)",
    re.I,
)
PER_AD = re.compile(r"\$([\d.]+) per qualifying unit for (ad_\d+) and \$([\d.]+) for (ad_\d+)")
DATED_TERMS = re.compile(r"signed contribution terms published and effective on (\d{4}-\d{2}-\d{2})", re.I)


def decimal(value):
    return None if value in (None, "") else Decimal(str(value))


def divide(numerator, denominator):
    return None if numerator is None or denominator is None or denominator <= 0 else Decimal(numerator) / denominator


def present(value, rounding=ROUND_HALF_EVEN):
    return None if value is None else value.quantize(CENT, rounding=rounding)


def rate(numerator, denominator):
    return divide(None if numerator is None else 100 * numerator, denominator)


def meets(numerator, denominator, operator, percent):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    lhs, rhs = 100 * numerator, percent * denominator
    assert operator in ("<=", ">="), operator
    return lhs <= rhs if operator == "<=" else lhs >= rhs


def historical_values(rows):
    # A pooled figure is unknown if any included delivery lacks that measure.
    counts = [r["outcomes"] for r in rows]
    numerators = [r["numerator"] for r in rows]
    denominators = [r["denominator"] for r in rows]
    outcome_known = bool(rows) and None not in counts
    secondary_known = bool(rows) and None not in numerators and all(d is not None and d > 0 for d in denominators)
    return {
        "delivery_ids": [r["delivery_id"] for r in rows],
        "outcome_report_ids": [r["outcome_id"] for r in rows],
        "secondary_report_ids": [r["secondary_id"] for r in rows],
        "spend_usd": Decimal(sum(r["spend_cents"] for r in rows)) / 100,
        "outcomes": sum(counts) if outcome_known else None,
        "numerator": sum(numerators) if secondary_known else None,
        "denominator": sum(denominators) if secondary_known else None,
        "primary_pending": any(r["outcome_settles_on"] and r["outcomes"] is None for r in rows),
        "secondary_pending": any(r["secondary_settles_on"] and r["numerator"] is None for r in rows),
    }


def observed_primary(objective, evidence, unit_value, incentive=None):
    count, spend = evidence["outcomes"], evidence["spend_usd"]
    if objective == "cost_per_outcome":
        return divide(spend, count)
    if objective == "max_confirmed_outcomes":
        return decimal(count)
    if count is None or unit_value is None:
        return None
    return count * (unit_value - (incentive or Decimal(0))) - spend


def latest_applicable(limits, horizon):
    candidates = [r for r in limits if r["effective_on"] <= horizon]
    if not candidates:
        return None
    order = lambda r: (r["effective_on"], r["reported_on"])
    best = max(candidates, key=order)
    assert sum(order(r) == order(best) for r in candidates) == 1
    return best


def request_taxonomy(requests, briefs, facts):
    cases = {}
    groups = defaultdict(list)
    for case, request in sorted(requests.items()):
        question = request["question"]
        allocation = next((name for name, pattern in ALLOCATION_RULES if re.search(pattern, question, re.I)),
                          "general_evidence_and_caps")
        if decimal(request["budget_usd"]) == 0:
            allocation = "zero_rollout_budget"
        flags = [key for key, pattern in FLAGS.items() if re.search(pattern, question, re.I)]
        threshold = re.search(r"require at least (\d+) confirmed outcomes", question, re.I)
        brief = briefs[request["campaign_id"]]
        cases[case] = {
            **{k: request[k] for k in ("campaign_id", "objective", "success_event", "secondary_metric",
                                       "secondary_operator", "secondary_limit_pct", "budget_usd", "as_of",
                                       "decision_deadline", "outcome_value_usd", "incentive_cost_usd", "question")},
            "subset": facts[case]["subset"], "allocation_requirement": allocation, "flags": flags,
            "brief_primary_metric": brief["fields"]["Primary metric"],
            "brief_qualifying_outcome": brief["fields"]["Qualifying outcome"],
            "brief_total_budget_usd": brief["parsed_total_budget_usd"],
            "brief_testing_allowance_usd": brief["parsed_testing_allowance_usd"],
            "minimum_confirmed_outcomes_for_unproven_option": int(threshold[1]) if threshold else None,
        }
        key = (allocation, request["objective"], request["success_event"],
               request["secondary_metric"], request["secondary_operator"])
        groups[key].append(case)
    return cases, [
        {"allocation_requirement": key[0], "objective": key[1], "success_event": key[2],
         "secondary_metric": key[3], "secondary_operator": key[4], "case_ids": case_ids}
        for key, case_ids in sorted(groups.items())
    ]


def constraint_profiles(cases, scope_rows, visible_limit_rows):
    scopes_by_case = group(scope_rows, "case_id")
    limits_by_case = group(visible_limit_rows, "case_id")
    profiles = {}
    for case, request in cases.items():
        scope_caps = [
            {"scope_id": r["scope_id"], "eligible": r["eligible"], "cap_usd": decimal(r["max_spend_usd"])}
            for r in scopes_by_case.get((case,), [])
        ]
        versions = limits_by_case.get((case,), [])
        current = [
            latest_applicable(records, request["as_of"])
            for records in group(versions, "scope_id", "ad_id").values()
        ]
        profiles[case] = {
            "scopes": scope_caps,
            "as_of_applicable_limit_candidates": [
                {key: r[key] for key in ("scope_id", "ad_id", "limit_id", "reported_on", "effective_on",
                                         "max_spend_usd", "remaining_capacity")}
                for r in current if r is not None
            ],
            "visible_future_effective_limit_ids": [
                r["limit_id"] for r in versions if r["effective_on"] > request["as_of"]
            ],
        }
    return profiles


def sample_audit(requests, safe_by_pair, scopes, limits_by_pair):
    comparisons = {}
    _, worked = read_csv("sample_output.csv")
    for row in worked:
        case = row["case_id"]
        request = requests[case]
        cutoff = request["as_of"]
        limit = decimal(request["secondary_limit_pct"])
        operator = request["secondary_operator"]
        metrics = []
        for item in json.loads(row["decision_metrics_json"], parse_float=Decimal):
            scope, ad = item["scope"]["scope_id"], item["ad_variant_id"]
            joined = safe_by_pair[(case, scope, ad)]
            evidence = historical_values(joined)
            primary = observed_primary(
                request["objective"], evidence, decimal(request["outcome_value_usd"]),
                decimal(request["incentive_cost_usd"]),
            )
            secondary = rate(evidence["numerator"], evidence["denominator"])
            status = {
                "primary": "confirmed" if primary is not None else "pending" if evidence["primary_pending"] else "unavailable",
                "secondary": "confirmed" if secondary is not None else "pending" if evidence["secondary_pending"] else "unavailable",
            }
            expected = {
                "primary_value": present(primary), "secondary_value": present(secondary),
                "primary_status": status["primary"], "secondary_status": status["secondary"],
                "secondary_pass": meets(evidence["numerator"], evidence["denominator"], operator, limit),
                "secondary_operator": operator, "secondary_limit_pct": limit,
                "primary_unit": "count" if request["objective"] == "max_confirmed_outcomes" else "USD",
                "secondary_unit": "percent", "primary_label": request["objective"],
                "secondary_label": request["secondary_metric"],
                "spend_usd": evidence["spend_usd"], "qualifying_outcomes": evidence["outcomes"],
                "secondary_numerator": evidence["numerator"], "secondary_denominator": evidence["denominator"],
            }
            primary_worked, secondary_worked = item["primary"], item["secondary"]
            published = {
                "primary_value": decimal(primary_worked["value"]), "secondary_value": decimal(secondary_worked["value"]),
                "primary_status": primary_worked["status"], "secondary_status": secondary_worked["status"],
                "secondary_pass": secondary_worked.get("meets_limit"),
                "secondary_operator": secondary_worked["operator"],
                "secondary_limit_pct": decimal(secondary_worked["limit"]),
                "primary_unit": primary_worked["unit"], "secondary_unit": secondary_worked["unit"],
                "primary_label": primary_worked["name"], "secondary_label": secondary_worked["name"],
            }
            for key in ("spend_usd", "qualifying_outcomes"):
                if key in item:
                    published[key] = item[key]
            for key in ("numerator", "denominator"):
                if key in secondary_worked:
                    published["secondary_" + key] = secondary_worked[key]
            metrics.append({
                "scope_id": scope, "ad_id": ad, **evidence,
                "primary_raw": primary, "secondary_percent_raw": secondary,
                "calculated": expected, "worked": published,
                "mismatches": [key for key in published if published[key] != expected[key]],
                "half_up_tie_differences": [
                    key for key, raw in (("primary_value", primary), ("secondary_value", secondary))
                    if present(raw, ROUND_HALF_UP) != present(raw)
                    and published[key] == present(raw)
                ],
            })

        allocations = json.loads(row["allocations_json"], parse_float=Decimal)
        remaining = decimal(request["budget_usd"]) - sum(decimal(a["allocation_usd"]) for a in allocations)
        scope_totals = defaultdict(Decimal)
        pair_totals = defaultdict(Decimal)
        for allocation in allocations:
            scope = allocation["scope"]["scope_id"]
            amount = decimal(allocation["allocation_usd"])
            scope_totals[scope] += amount
            pair_totals[(scope, allocation["ad_variant_id"])] += amount
        cap_checks = []
        for (scope, ad), total in pair_totals.items():
            cap = decimal(scopes[scope]["max_spend_usd"])
            applicable = latest_applicable(limits_by_pair.get((case, scope, ad), []), cutoff)
            ad_cap = decimal(applicable["max_spend_usd"]) if applicable else None
            cap_checks.append({
                "scope_id": scope, "ad_id": ad, "allocation_usd": total, "scope_total_usd": scope_totals[scope],
                "scope_cap_usd": cap, "ad_cap_usd": ad_cap, "eligible": scopes[scope]["eligible"] == 1,
                "passes_spend_caps": (cap is None or scope_totals[scope] <= cap) and (ad_cap is None or total <= ad_cap),
                "limit_id": applicable["limit_id"] if applicable else None,
            })
        tests = [t for t in json.loads(row["comparisons_json"], parse_float=Decimal) if "estimated_cost_usd" in t]
        comparisons[case] = {
            "metrics": metrics, "allocations": allocations, "cap_checks_at_as_of": cap_checks,
            "unallocated_calculated_usd": remaining, "unallocated_worked_usd": decimal(row["unallocated_budget_usd"]),
            "raw_rationale": row["rationale"], "priced_worked_tests": tests,
        }
    return comparisons


def forecast_outcomes(price, counts, observed_spend):
    return divide(price * counts if counts is not None else None, observed_spend)


def economics_for_cases(cases, safe_by_case, all_limits, visible_limits):
    results = {}
    for case, request in cases.items():
        if request["objective"] != "net_value":
            continue
        cutoff = request["as_of"]
        question = request["question"]
        fixed = request["allocation_requirement"] == "full_budget_exclusive_finance"
        per_ad_values = PER_AD.search(question)
        term_date = DATED_TERMS.search(question)
        terms = {}
        if per_ad_values:
            assert term_date and term_date[1] <= cutoff, case
            terms = {ad: Decimal(value) for value, ad in (per_ad_values.groups()[:2], per_ad_values.groups()[2:])}
        structured = decimal(request["outcome_value_usd"])
        incentive = decimal(request["incentive_cost_usd"])
        return_rows = []
        for (scope, ad), rows in sorted(group(safe_by_case[(case,)], "scope_id", "ad_id").items()):
            if rows[0]["eligible"] != 1:
                continue
            versions = visible_limits.get((case, scope, ad), [])
            limit = latest_applicable(versions, cutoff)
            signed = SIGNED_RESERVATION.search(limit["reason"]) if limit else None
            if fixed and not signed:
                continue
            unit = Decimal(signed[2]) if signed else terms.get(ad) if terms else structured
            if unit is None:
                continue
            evidence = historical_values(rows)
            price = Decimal(signed[1]) if signed else None
            historical = observed_primary("net_value", evidence, unit, incentive)
            # Only the full-budget contract specifies this projection and integral rounding.
            projected = forecast_outcomes(price, evidence["outcomes"], evidence["spend_usd"]) if fixed else None
            whole = int(projected.to_integral_value(rounding=ROUND_FLOOR)) if projected is not None else None
            margin = unit - (incentive or Decimal(0))
            projected_net = whole * margin - price if whole is not None else None
            scope_cap = decimal(rows[0]["scope_cap_usd"])
            ad_cap = decimal(limit["max_spend_usd"]) if limit else None
            capacity = limit["remaining_capacity"] if limit else None
            return_rows.append({
                "scope_id": scope, "ad_id": ad, **evidence,
                "unit_contribution_usd": unit, "explicit_per_outcome_incentive_usd": incentive,
                "term_source": limit["limit_id"] if signed else "dated request text" if terms else "request.outcome_value_usd",
                "term_publication": limit["reported_on"] if signed else term_date[1] if terms else None,
                "term_effective": limit["effective_on"] if signed else term_date[1] if terms else None,
                "unit_value_already_net_of_offer_credits": bool(terms and "already reflect returns and offer credits" in question),
                "historical_net_usd": historical, "historical_net_per_media_dollar": divide(historical, evidence["spend_usd"]),
                "marginal_value_of_one_reversed_outcome_usd": margin,
                "fixed_reservation_price_usd": price, "projected_count_unrounded": projected,
                "projected_whole_count": whole, "projected_net_usd": projected_net,
                "passes_declared_funding_thresholds": {
                    "positive_projected_contribution": projected_net > 0 if projected_net is not None else None,
                    "secondary": meets(evidence["numerator"], evidence["denominator"],
                                       request["secondary_operator"], Decimal(request["secondary_limit_pct"])),
                    "price_within_budget_and_caps": (
                        price <= min(v for v in (decimal(request["budget_usd"]), scope_cap, ad_cap) if v is not None)
                    ) if price is not None else None,
                    "capacity_if_quote_has_outcome_cap": whole <= capacity
                    if whole is not None and capacity is not None else None,
                },
            })
        if fixed:
            assert len(return_rows) == 2 and all(len(r["delivery_ids"]) == 1 for r in return_rows), case
        if terms:
            assert {r["ad_id"] for r in return_rows} == terms.keys(), case
        results[case] = {
            "classified_economics": "visible_signed_reservation" if fixed else "dated_request_per_ad" if terms else "structured",
            "budget_usd": request["budget_usd"], "cutoff": cutoff, "placements": return_rows,
            "excluded_future_limit_versions": [
                {"limit_id": r["limit_id"], "reported_on": r["reported_on"], "reason": r["reason"]}
                for r in all_limits.get((case,), []) if r["reported_on"] > cutoff
            ],
        }
    return results


def signed_count_projection(cases, safe_by_case, limits_by_pair):
    results = {}
    for case, request in cases.items():
        if request["allocation_requirement"] != "one_indivisible_signed_block":
            continue
        options = []
        for (scope, ad), rows in sorted(group(safe_by_case[(case,)], "scope_id", "ad_id").items()):
            limit = latest_applicable(limits_by_pair.get((case, scope, ad), []), request["as_of"])
            if not limit or not limit["reason"].startswith("Signed indivisible booking"):
                continue
            assert len(rows) == 1 and rows[0]["eligible"] == 1, case
            observed = historical_values(rows)
            price = decimal(limit["max_spend_usd"])
            projected = forecast_outcomes(price, observed["outcomes"], observed["spend_usd"])
            options.append({
                **observed, "scope_id": scope, "ad_id": ad, "limit_id": limit["limit_id"], "price_usd": price,
                "unrounded_projection": projected, "whole_outcomes": int(projected.to_integral_value(rounding=ROUND_FLOOR))
                if projected is not None else None,
                "passes_settled_secondary": meets(observed["numerator"], observed["denominator"],
                                                  request["secondary_operator"], Decimal(request["secondary_limit_pct"])),
            })
        assert len(options) == 2, case
        results[case] = options
    return results


def bundle_examples(cases, scopes, limits_by_pair):
    results = {}
    for case in ("case_293", "case_442"):
        request = cases[case]
        assert all(fragment in request["question"] for fragment in (
            "spend $60 on ad_13", "spend $60 on ad_12", "spend $42 on Seattle ad_13",
            "$58 on Boston ad_12", "1 uninstall from 12 Seattle installs and 1 from 18 Boston installs",
        ))
        placements = {r["region"]: r for r in scopes.values() if r["case_id"] == case and r["eligible"] == 1}
        options = {
            "Seattle": [("Seattle", "ad_13", 60, 12, 3, 20)],
            "Boston": [("Boston", "ad_12", 60, 8, 1, 20)],
            "both_standalones": [("Seattle", "ad_13", 60, 12, 3, 20), ("Boston", "ad_12", 60, 8, 1, 20)],
            "bundle": [("Seattle", "ad_13", 42, 10, 1, 12), ("Boston", "ad_12", 58, 7, 1, 18)],
        }
        rows = {}
        for option, legs in options.items():
            spend = sum(leg[2] for leg in legs)
            events = sum(leg[4] for leg in legs)
            installs = sum(leg[5] for leg in legs)
            local = []
            for market, ad_id, cost, outcomes, numerator, denominator in legs:
                scope = placements[market]
                cap = latest_applicable(limits_by_pair.get((case, scope["scope_id"], ad_id), []), request["as_of"])
                local.append({
                    "market": market, "ad_id": ad_id, "scope_id": scope["scope_id"], "spend_usd": cost,
                    "outcomes": outcomes, "numerator": numerator, "denominator": denominator,
                    "percent": rate(numerator, denominator),
                    "within_scope_and_ad_caps": all(cost <= ceiling for ceiling in (
                        scope["max_spend_usd"], cap["max_spend_usd"] if cap else None) if ceiling is not None),
                    "limit_id": cap["limit_id"] if cap else None,
                    "passes_funded_market_rule": meets(numerator, denominator, "<=", Decimal(12))
                    if case == "case_442" else None,
                })
            rows[option] = {
                "spend_usd": spend, "outcomes": sum(r["outcomes"] for r in local),
                "secondary_percent": rate(events, installs), "numerator": events, "denominator": installs,
                "within_budget": spend <= Decimal(request["budget_usd"]),
                "passes_rollout_guardrail": meets(events, installs, "<=", Decimal(request["secondary_limit_pct"])),
                "legs": local,
            }
        results[case] = rows
    return results


def test_example_math(cases, worked, scopes, visible_limits):
    result = {}
    for case in ("case_636", "case_637"):
        sample = worked[case]
        comparison = sample["priced_worked_tests"][0]
        remaining = sample["unallocated_calculated_usd"]
        media = Decimal(25)
        fee = Decimal(0)
        cost = 2 * media + fee
        assert comparison["estimated_cost_usd"] == cost
        assert comparison["available_for_test_usd"] == remaining
        assert comparison["fits_budget"] == (remaining >= cost)
        result[case] = {"media_per_arm_usd": media, "one_time_fee_usd": fee, "total_cost_usd": cost,
                        "remaining_usd": remaining, "equal_arm_affordability_usd": (remaining - fee) / 2,
                        "headroom_usd": remaining - cost, "fits_budget": remaining >= cost}
    for case in ("case_50", "case_88", "case_433", "case_459"):
        request = cases[case]
        approvals = [
            r for (owner, _, _), rows in visible_limits.items() if owner == case for r in rows
            if r["effective_on"] <= request["as_of"]
            and ("start date is day zero" in r["reason"].lower())
        ]
        assert len(approvals) == 1, case
        approval = approvals[0]
        text = approval["reason"]
        if case in ("case_50", "case_88"):
            pattern = r"January 28.*?\$(\d+) for each arm.*?\$(\d+) once.*?book (\d+) distinct.*?with (\d+) available.*?and (\d+) assigned"
            media, fee, required, available, throughput = map(int, re.search(pattern, text).groups())
            chicago_cap, = [r["max_spend_usd"] for r in scopes.values() if r["case_id"] == case and r["region"] == "Chicago"]
            rollout = decimal(chicago_cap) + decimal(approval["max_spend_usd"])
            quotes = [("signed", 2 * media + fee, required, available, throughput)]
            start, deadline = date(2026, 1, 28), date(2026, 1, 31)
        else:
            standard = re.search(r"Standard costs \$(\d+) total, needs (\d+).*?has (\d+).*?delivers (\d+)", text)
            accelerated = re.search(r"Accelerated costs \$(\d+) total, needs (\d+).*?deliver (\d+).*?has (\d+)", text)
            cost, required, throughput, available = map(int, accelerated.groups())
            quotes = [("standard", *map(int, standard.groups())),
                      ("accelerated", cost, required, available, throughput)]
            rollout = decimal(approval["max_spend_usd"])
            start, deadline = date(2026, 2, 22), date(2026, 2, 25)
        assert re.search(r"(?:two days after delivery|two more days after delivery)", text, re.I)
        remaining = decimal(request["budget_usd"]) - rollout
        result[case] = {"rollout_at_documented_caps_scenario_usd": rollout, "remaining_usd": remaining,
                        "quote_id": approval["limit_id"], "publication": approval["reported_on"], "options": []}
        for name, cost, required, available, throughput in quotes:
            delivery_days = (required + throughput - 1) // throughput
            readout = start + timedelta(days=delivery_days + 2)
            result[case]["options"].append({
                "name": name, "cost_usd": cost, "required_per_arm": required, "unique_available_per_arm": available,
                "throughput_per_arm_per_day": throughput, "start": start.isoformat(), "delivery_days": delivery_days,
                "review_days": 2, "conditional_result_date": readout.isoformat(), "deadline": deadline.isoformat(),
                "fits_budget": remaining >= cost, "fits_unique_inventory": available >= required,
                "fits_deadline_if_inventory_available": readout <= deadline,
                "feasible_at_caps_scenario": remaining >= cost and available >= required and readout <= deadline,
            })
    for case, item in cases.items():
        match = re.search(r"at least \$([\d.]+) of media per arm(?: plus a one-time \$([\d.]+) setup fee)?",
                          item["question"], re.I)
        if match:
            media, fee = decimal(match[1]), decimal(match[2])
            result[case] = {"media_per_arm_usd": media, "one_time_fee_usd": fee or Decimal(0),
                            "total_cost_usd": 2 * media + (fee or Decimal(0))}
    return result


def formula_reference(worked, net, bundles, fixed, tests, video_example):
    def item(expression, source, status, example):
        return {"formula": expression, "source": source, "status": status, "example": example}

    boston = next(r for r in worked["case_01"]["metrics"]
                  if r["scope_id"] == "scope_110" and r["ad_id"] == "ad_13")
    target = next(r for r in worked["case_03"]["metrics"]
                  if r["scope_id"] == "scope_76" and r["ad_id"] == "ad_08")
    bose = next(r for r in net["case_27"]["placements"] if r["ad_id"] == "ad_124")
    book = next(r for r in net["case_59"]["placements"] if r["ad_id"] == "ad_101")
    at_t = [
        r for r in worked["case_07"]["metrics"]
        if (r["scope_id"], r["ad_id"]) in {("scope_92", "ad_31"), ("scope_48", "ad_28")}
    ]
    count = sum(r["outcomes"] for r in at_t)
    numer, denom = sum(r["numerator"] for r in at_t), sum(r["denominator"] for r in at_t)
    spend = sum(r["spend_usd"] for r in at_t)
    sample_barnes = next(r for r in net["case_12"]["placements"] if r["scope_id"] == "scope_101" and r["ad_id"] == "ad_53")
    return {
        "F01_cost_per_qualifying_outcome": item(
            "C = S/Q when Q > 0, else null", "AT&T, Cadbury, Postman and Starbucks briefs; case_01 worked",
            "documented and verified", {"case": "case_01", "spend": boston["spend_usd"],
                                        "outcomes": boston["outcomes"], "cost": boston["primary_raw"]}),
        "F02_qualifying_count": item(
            "Q = sum of compatible, disjoint qualifying event counts", "Target brief; cases 03 and 07 worked",
            "documented and verified", {"case": "case_07", "summands": [r["outcomes"] for r in at_t], "total": count}),
        "F03_secondary_rate_and_operator": item(
            "P = 100*N/D for D>0; compare 100*N with L*D using request operator",
            "dataset/output_json.md and case_01 worked", "documented and verified",
            {"N": 3, "D": 25, "P": rate(3, 25), "operator": "<=", "limit_pct": 10,
             "passes": meets(3, 25, "<=", Decimal(10))}),
        "F04_pooled_ratios": item(
            "C_pool = sum(S_i)/sum(Q_i); P_pool = 100*sum(N_i)/sum(D_i)",
            "Problem statement comparison guidance; AT&T case_07 worked pooled secondary",
            "verified arithmetic; eligibility to pool is case-specific",
            {"case": "case_07", "spend": spend, "outcomes": count, "cost_per_outcome": divide(spend, count),
             "numerator": numer, "denominator": denom, "percent": rate(numer, denom)}),
        "F05_historical_net_value": item(
            "V = Q*(v-c)-S; subtract c only when separately applicable",
            "Bose and Barnes & Noble briefs; cases 12 and 27 worked", "documented and verified",
            {"case": "case_27", "ad_id": "ad_124", "count": bose["outcomes"], "unit": bose["unit_contribution_usd"],
             "spend": bose["spend_usd"], "net": bose["historical_net_usd"]}),
        "F06_net_efficiency_and_reversal": item(
            "net efficiency V/S for S>0; one reversal changes V by -(v-c) at fixed spend",
            "Worked case_12 comparison per media dollar; worked case_27 reversal",
            "request-specific and verified",
            {"case_12_net_per_dollar": sample_barnes["historical_net_per_media_dollar"],
             "case_27_change_in_net": -bose["marginal_value_of_one_reversed_outcome_usd"]}),
        "F07_whole_booking_projection": item(
            "Q_hat = floor(x*Q/S) for positive S and known comparable Q",
            "Signed indivisible requests including case_54; signed finance cases",
            "documented for these contracts and calculated from source",
            {"case": "case_54", "option": fixed["case_54"][0]}),
        "F08_reservation_net_value": item(
            "V_hat = floor(x*Q/S)*(v-c)-x where the signed booking requires whole outcomes",
            "case_59 request; ad-limit_737", "documented and calculated from source",
            {"case": "case_59", "spend": book["fixed_reservation_price_usd"],
             "count": book["projected_whole_count"], "unit": book["unit_contribution_usd"],
             "incentive": book["explicit_per_outcome_incentive_usd"], "projected_net": book["projected_net_usd"]}),
        "F09_rollout_budget_and_caps": item(
            "U=B-sum(x_i); sum_scope(x_i)<=scope_cap; x_scope_ad<=applicable_ad_cap",
            "Problem statement output contract; case_01 worked and ad-limit_01",
            "documented and verified",
            {"case": "case_01", "budget": 180, "allocations": [55, 110],
             "unallocated": worked["case_01"]["unallocated_calculated_usd"]}),
        "F10_integer_secondary_threshold": item(
            "For <=, max N=floor(L*D/100); for >=, min N=ceil(L*D/100)",
            "case_03 asks largest count; percent and operator fields",
            "documented arithmetic and verified inputs",
            {"case": "case_03", "reviewed": target["denominator"], "limit_percent": 6,
             "maximum_late_orders": (Decimal(6) * target["denominator"] / 100).to_integral_value(rounding=ROUND_FLOOR),
             "minimum_successes_at_90_percent_of_23": (Decimal(90) * 23 / 100).to_integral_value(rounding=ROUND_CEILING)}),
        "F11_test_price_and_affordability": item(
            "T=sum(arm media)+one_time_fee; test fits current balance if T<=U",
            "Problem statement A/B comparison; cases 636/637 worked; ad-limit_10 quote",
            "documented and verified", {"case_636": tests["case_636"], "case_637": tests["case_637"]}),
        "F12_test_days_and_inventory": item(
            "days=max_i ceil(required_i / per_day_i); readout=start+days+review_days; require unique inventory",
            "ad-limit_10 and approved Postman quotes ad-limit_698 / ad-limit_701",
            "documented for these quotes and calculated from source",
            {"ikea": tests["case_50"]["options"], "postman": tests["case_459"]["options"]}),
        "F13_projected_mix_guardrail": item(
            "P_rollout=100*sum(predicted events)/sum(predicted denominator); market caps separately if requested",
            "Fixed projected counts in requests case_293 and case_442", "documented and calculated from source",
            {"case_293_standalones": bundles["case_293"]["both_standalones"],
             "case_442_bundle": bundles["case_442"]["bundle"]}),
        "F14_capacity_and_linear_extrapolation": item(
            "If justified, q_i=x_i*Q_i/S_i and d_i=x_i*D_i/S_i; q_i<=available capacity in matching units",
            "Ad limit capacity fields and case-specific forecast language", "conditional model, unresolved as default",
            {"illustrative_spend": 50, "observed_spend": 100, "observed_outcomes": 12,
             "observed_denominator": 24, "projected_outcomes": 6, "projected_denominator": 12,
             "example_capacity": 5, "capacity_passes": False}),
        "F15_display_precision": item(
            "Display non-integer money/rates to 0.01 using Decimal half-even for audit; compare before rounding",
            "Worked CSV values; SUBMISSION.md specifies shape without a universal precision rule",
            "audit convention checked against structured worked rows",
            {"example": "case_02 ad_02", "spend": 82, "outcomes": 16, "raw": divide(82, 16),
             "display": present(divide(82, 16)), "half_up_display": present(divide(82, 16), ROUND_HALF_UP)}),
        "F16_observed_relative_lift": item(
            "100*(treatment/control-1) for positive matched control value",
            "case_32 worked comparison for fulfilled pickups at equal spend", "verified for that comparison",
            {"treatment": 18, "control": 12, "relative_outcome_lift_percent": 100 * (divide(18, 12) - 1)}),
        "F17_engagement_rates": item(
            "CTA per 100 segment starts = 100*segment CTA clicks/playbacks_at_start; CTR=100*clicks/impressions",
            "Problem statement delivery and creative guidance; case_34 worked rationale",
            "segment rates verified; CTR is a descriptive funnel rate",
            {"segment_rates": video_example, "ctr_example": {"clicks": 168, "impressions": 6400,
                                                              "percent": rate(168, 6400), "delivery_id": "delivery_01"}}),
        "F18_request_specific_evidence_floor": item(
            "Require settled Q >= stated minimum before funding an unproven option",
            "Scored case_81 and other minimum-count requests", "documented for flagged requests",
            {"case": "case_81", "required": 10, "hypothetical_q_9_passes": 9 >= 10, "hypothetical_q_10_passes": 10 >= 10}),
    }


def comparison_audit(comp, safe):
    delivery = {r["delivery_id"]: r for r in safe}
    results = {}
    for key, members in sorted(group(comp, "case_id", "comparison_id", "arm_id").items()):
        case, comparison, arm = key
        rows = [delivery[r["delivery_id"]] for r in members]
        if case in {"case_01", "case_32"}:
            evidence = historical_values(rows)
            results["/".join(key)] = {
                **evidence, "unit_cost": divide(evidence["spend_usd"], evidence["outcomes"]),
                "secondary_percent": rate(evidence["numerator"], evidence["denominator"]),
            }
    return results


def worked_narrative_checks(worked, video):
    chicago = next(
        r for r in worked["case_03"]["metrics"] if r["scope_id"] == "scope_76" and r["ad_id"] == "ad_08"
    )
    assert (chicago["numerator"], chicago["denominator"]) == (4, 23)
    difference = {
        "case_id": "case_03", "scope_id": "scope_76", "ad_id": "ad_08",
        "worked_rationale_fragment": "four late orders out of 23",
        "verified_chicago_numerator": chicago["numerator"], "verified_chicago_denominator": chicago["denominator"],
        "other_scope": "scope_115",
        "interpretation": "Chicago 4/23 matches the narrative and Chicago structured row. The 4/21 row belongs to Twin Cities.",
    }
    assert difference["worked_rationale_fragment"] in worked["case_03"]["raw_rationale"]
    segments = [
        {"segment_report_id": r["segment_report_id"], "cta_clicks": r["cta_clicks"],
         "playbacks_at_start": r["playbacks_at_start"],
         "cta_clicks_per_100_starts": rate(r["cta_clicks"], r["playbacks_at_start"])}
        for r in video if r["case_id"] == "case_34"
        and r["segment_report_id"] in {"video-segment_443", "video-segment_473"}
    ]
    assert [present(r["cta_clicks_per_100_starts"]) for r in segments] == [Decimal("0.71"), Decimal("5.28")]
    return difference, segments


def main():
    sql = {"cutoff_selected_snapshots": SAFE, "visible_limits": LIMIT_VERSIONS,
           "comparison_memberships": COMPARISON, "video_intervals": VIDEO,
           "read_scopes": READ_SCOPES, "read_limit_history": READ_LIMITS,
           "all_event_labels": "SELECT DISTINCT event, stage FROM outcome_reports.outcome_reports ORDER BY event, stage",
           "all_secondary_labels": "SELECT DISTINCT metric FROM secondary_reports.secondary_reports ORDER BY metric"}
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests, briefs, facts = bootstrap(db)
        rows = {name: [dict(row) for row in db.execute(query)] for name, query in sql.items()}
    safe = rows["cutoff_selected_snapshots"]
    scopes = {r["scope_id"]: r for r in rows["read_scopes"]}
    by_pair = group(safe, "case_id", "scope_id", "ad_id")
    limits = group(rows["visible_limits"], "case_id", "scope_id", "ad_id")
    cases, grouped = request_taxonomy(requests, briefs, facts)
    worked = sample_audit(requests, by_pair, scopes, limits)
    net = economics_for_cases(cases, group(safe, "case_id"), group(rows["read_limit_history"], "case_id"), limits)
    fixed = signed_count_projection(cases, group(safe, "case_id"), limits)
    bundles = bundle_examples(cases, scopes, limits)
    tests = test_example_math(cases, worked, scopes, limits)
    case_03_narrative, video_example = worked_narrative_checks(worked, rows["video_intervals"])
    results = {
        "cases": cases, "taxonomy_groups": grouped,
        "constraint_profiles": constraint_profiles(cases, rows["read_scopes"], rows["visible_limits"]),
        "campaign_metric_reference": briefs,
        "observed_event_stage_labels": rows["all_event_labels"], "observed_secondary_labels": rows["all_secondary_labels"],
        "case_objective_counts": [dict(subset=k[0], objective=k[1], count=n)
                                  for k, n in sorted(Counter((r["subset"], r["objective"]) for r in cases.values()).items())],
        "allocation_counts": dict(Counter(r["allocation_requirement"] for r in cases.values())),
        "secondary_by_operator": [dict(subset=k[0], metric=k[1], operator=k[2], count=n)
                                  for k, n in sorted(Counter((r["subset"], r["secondary_metric"], r["secondary_operator"])
                                                             for r in cases.values()).items())],
        "worked_examples": worked, "worked_completed_comparisons": comparison_audit(rows["comparison_memberships"], safe),
        "worked_context_checks": {"case_03_geography": case_03_narrative, "case_34_segment_engagement": video_example},
        "net_value_cases": net, "signed_count_projection": fixed, "starbucks_fixed_options": bundles, "test_examples": tests,
        "explicit_capacity_records": [r for r in rows["read_limit_history"] if r["remaining_capacity"] is not None],
        "formula_reference": formula_reference(worked, net, bundles, fixed, tests, video_example),
        "sql_execution": {name: {"sql": query.strip(), "rows": len(rows[name])} for name, query in sql.items()},
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(results, handle, sort_keys=True, indent=2, ensure_ascii=False, default=str)
        handle.write("\n")
    print(f"Wrote {len(cases)} request classifications and {len(worked)} worked audits to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
