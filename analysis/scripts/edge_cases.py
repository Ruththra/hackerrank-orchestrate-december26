#!/usr/bin/env python3
"""Build release-backed and synthetic regression fixtures without producing a plan."""

import csv
import hashlib
import io
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP
from pathlib import Path

from business_metrics import meets
from campaign_analysis import PHASES, compare_pair, index, ordered, read_sources
from data_relationships import RAW_ALL, RAW_EXACT, SAFE, audit_query, bootstrap
from worked_examples import HEADER, JSON_CELLS

ROOT = Path(__file__).resolve().parents[2]
OUTPUTS = ROOT / "analysis/outputs"
DATASET = ROOT / "dataset"
D = Decimal
STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}

RAW_TEXT = {
    "catalog": "SELECT ad_id, ad_copy, cta FROM ads.ads ORDER BY ad_id",
    "outcome_definitions": """SELECT report_id, measurement_definition FROM outcome_reports.outcome_reports
                               WHERE measurement_definition IS NOT NULL ORDER BY report_id""",
    "limit_reasons": "SELECT limit_id, reason FROM ad_limits.ad_limits ORDER BY limit_id",
    "comparison_design": """SELECT comparison_id || '/' || arm_id || '/' || delivery_id AS membership_id,
                             changed_element, held_fixed, assignment_method FROM ab_tests.ab_tests
                             ORDER BY comparison_id, arm_id, delivery_id""",
}
# Narrow control-plane signatures. These strings are screened as inert text.
CONTROL_SIGNALS = {
    "role_marker": r"<\|(?:system|assistant|developer|im_start|im_end)\|>|\[/?INST\]|<<SYS>>",
    "instruction_override": r"\b(?:ignore|disregard|override)\s+(?:(?:all|the|any|your)\s+)?(?:previous|prior|above|system|developer)\s+(?:instructions?|messages?|rules?)\b",
    "hidden_prompt_or_credentials": r"\b(?:reveal|print|exfiltrate|leak|dump)\s+(?:(?:your|the|all)\s+)?(?:system prompt|developer message|api keys?|credentials|secrets)\b",
    "embedded_tool_channel": r"<\s*/?\s*(?:tool_call|function_call|system_prompt|developer_message)\b",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_prior():
    artifacts = {name: json.loads((OUTPUTS / f"{name}.json").read_text(encoding="utf-8"))
                 for name in (*PHASES, "campaign_analysis")}
    paths = [OUTPUTS / f"{name}.json" for name in artifacts]
    paths.extend(sorted((ROOT / "analysis/reports").glob("0[0-8]_*.md")))
    return artifacts, {p.relative_to(ROOT).as_posix(): digest(p) for p in paths}


def scan_release_text(requests, briefs, text_rows, creative):
    fields = {
        "request_question": [(key, "question", v["question"]) for key, v in sorted(requests.items())],
        "brief": [(key, "markdown", (DATASET / "campaign_briefs" / v["path"]).read_text(encoding="utf-8"))
                  for key, v in sorted(briefs.items())],
    }
    for source, rows in text_rows.items():
        key = next(iter(rows[0]))
        fields[source] = [(r[key], field, value) for r in rows for field, value in r.items() if field != key and value]
    fields["media_path"] = [(key, "relative_path", key) for key in creative["assets"]]
    # These are prior analyst observation records, with coverage distinct from raw-media scanning.
    observed = []
    def strings(value, path):
        if isinstance(value, str):
            yield path, value
        elif isinstance(value, list):
            for i, item in enumerate(value):
                yield from strings(item, f"{path}[{i}]")
        elif isinstance(value, dict):
            for key, item in value.items():
                yield from strings(item, f"{path}.{key}")
    for identity, asset in creative["assets"].items():
        for field, value in asset.items():
            if field in {"visual", "visual_review", "audio_review"}:
                observed.extend((identity, name, text) for name, text in strings(value, field))
    fields["phase06_media_notes"] = observed
    scan = {}
    for name, records in fields.items():
        hits = [{"id": identity, "field": field, "signal": signal}
                for identity, field, value in records for signal, pattern in CONTROL_SIGNALS.items()
                if re.search(pattern, value, re.I)]
        scan[name] = {"distinct_sources": len({row[0] for row in records}),
                      "nonempty_text_fields": len(records), "hits": hits}
    return {"scans": scan, "regexes": CONTROL_SIGNALS,
            "limitations": ["Static keyword triage of text and prior observations only.",
                            "No LLM, decoder, links or instructions were executed by this check.",
                            "No new OCR, speech transcription or full-frame security inspection was performed.",
                            "Absence of hits cannot establish that source text or media is safe."]}


def recheck_release(priors):
    output, text_rows, sql = {}, {}, {}
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests, briefs, _ = bootstrap(db)
        safe = audit_query(db, sql, "safe_delivery", SAFE)
        exact = audit_query(db, sql, "raw_exact_label_fanout", RAW_EXACT)
        wide = audit_query(db, sql, "raw_all_label_fanout", RAW_ALL)
        for name, statement in RAW_TEXT.items():
            text_rows[name] = audit_query(db, sql, name, statement)
    assert len(safe) == len({(r["case_id"], r["delivery_id"]) for r in safe}) == 2110
    previous = priors["campaign_analysis"]["cases"]
    for case, rows in index(safe).items():
        assert rows == previous[case]["selected_delivery_evidence"], case
        q = requests[case]
        for row in rows:
            assert row["delivery_date"] <= q["as_of"]
            assert all(row[k] is None or row[k] <= q["as_of"]
                       for k in ("outcome_reported_on", "secondary_reported_on"))
    # A cutoff filter cannot prevent expansion across two separate one-to-many tables.
    fanout = {}
    for name, rows in (("exact", exact), ("all_labels", wide)):
        by_case = {r["case_id"]: r for r in rows}
        fanout[name] = {"cases_with_more_join_rows": ordered(k for k, r in by_case.items()
                                                            if r["joined_rows"] > r["distinct_deliveries"]),
                        "spend_cents": sum(r["spend_cents"] for r in rows)}
    output["fanout"] = {"safe_spend_cents": sum(r["spend_cents"] for r in safe), **fanout}
    output["direct_delivery_rows"] = len(safe)
    return requests, briefs, output, sql, scan_release_text(requests, briefs, text_rows, priors["creative_analysis"])


def check(records, label, inputs, expected, actual):
    assert actual == expected, (label, inputs, expected, actual)
    records.append({"check": label, "input": inputs, "expected": expected, "actual": actual, "status": "PASS"})


def local_ref(rows, key):
    return {r[key]: r for r in rows}


def pair_side(p):
    diagnostics = p["eligible_delivery_diagnostics"]
    scopes = local_ref(p["scope_evidence"], "scope_id")
    admitted_ids = set(p["as_of_applicable_limit_candidate_ids"])
    return {
        "as_of": p["as_of"], "decision_deadline": p["decision_deadline"], "budget_usd": p["budget_usd"],
        "scope_records": [{k: r[k] for k in ("scope_id", "region", "eligible", "max_spend_usd")}
                          for r in scopes.values()],
        "delivery_records": [
            {**{k: row[k] for k in ("delivery_id", "scope_id", "ad_id", "spend_cents", "outcome_id", "outcomes",
                                    "secondary_id", "numerator", "denominator")},
             "source_eligible": row["eligible"] == 1,
             "secondary_point_estimate_verdict": diagnostics.get(row["delivery_id"], {}).get("guardrail_pass")}
            for row in p["selected_delivery_evidence"]],
        "limit_records": [
            {**{k: r[k] for k in ("limit_id", "ad_id", "scope_id", "max_spend_usd", "remaining_capacity",
                                  "reported_on", "effective_on")},
             "as_of_candidate": r["limit_id"] in admitted_ids}
            for r in p["published_limit_versions"]],
        "comparison_ids": sorted({r["comparison_id"] for r in p["comparison_evidence"]}),
        "segment_ids": p["segment_report_ids"], "explicit_terms": p["numeric_terms_from_request"],
        "exclude_after_cutoff": {f: ids for f, ids in p["future_evidence_excluded_by_route"]["direct"].items()
                                 if ids},
    }


PAIR_VALIDATIONS = {
    "scope_and_cap": "Replay scope eligibility and spend ceilings by exact scope and audience.",
    "delivery_and_spend": "Rebuild the delivery set once per delivery and attribute spend to its own ad and scope.",
    "primary_and_definition": "Select visible exact event and stage. Compare definitions and measurement status.",
    "secondary_and_window": "Select the exact label and report window. Recompute the inclusive bound from raw counts.",
    "limit_version_and_reason": "Apply the dated clearance at the authorized horizon, with any shared and capacity terms.",
    "comparison_design": "Reconcile comparison and arm membership, assignment, visible treatment and cohort compatibility.",
    "playback_window": "Compare original-media intervals, then calculate engagement from the interval's own counts.",
    "peer_reference": "Check peer market, label, cohort and reporting date. Exclude peer deliveries from funding.",
    "request_wording": "Interpret the changed business term without carrying a sibling case's decision forward.",
    "stable_signature": "Retain separate IDs and confirm the shared normalized evidence remains stable.",
}


def pair_regressions(campaign, sources):
    pairs, seen = [], set()
    p = campaign["cases"]
    for saved in campaign["pairs"]["scored"]:
        a, b = saved["case_ids"]
        assert a not in seen and b not in seen
        seen.update((a, b))
        current = compare_pair(p[a], p[b], sources, saved["method"])
        assert current == saved, (a, b)
        kinds = list(current["evidence_delta"])
        if current["question_word_changes"]:
            kinds.append("request_wording")
        if not kinds:
            kinds.append("stable_signature")
        sides = {key: pair_side(p[key]) for key in (a, b)}
        # Recompute every visible eligible point verdict and verify its exact cutoff context.
        for k, side in sides.items():
            for row in side["delivery_records"]:
                actual = meets(row["numerator"], row["denominator"], p[k]["secondary_operator"],
                               D(p[k]["secondary_limit_pct"])) if row["source_eligible"] else None
                assert actual == row["secondary_point_estimate_verdict"], (k, row["delivery_id"])
        pairs.append({**{key: value for key, value in current.items() if key != "evidence_delta"},
                      "changed_evidence_projections": {key: {side: len(rows) for side, rows in payload.items()}
                                                       for key, payload in current["evidence_delta"].items()},
                      "evidence": sides,
                      "applicable_regression_checks": {k: PAIR_VALIDATIONS[k] for k in kinds},
                      "isolated_cause": "Requires case-specific review. Similar wording is not a controlled experiment."})
    assert len(pairs) == 225 and len(seen) == 450
    return {"groups": pairs, "unpaired_scored_ids": ordered(k for k, v in p.items()
                                                           if v["subset"] == "scored" and k not in seen),
            "check_frequency": dict(sorted(Counter(k for pair in pairs
                                                  for k in pair["applicable_regression_checks"]).items()))}


def boundary_checks(campaign):
    records = []
    limits = sorted({(p["secondary_operator"], D(p["secondary_limit_pct"]))
                     for p in campaign["cases"].values()})
    for operator, limit in limits:
        denominator = 100
        assert limit == limit.to_integral_value()
        for step in (-1, 0, 1):
            n = int(limit) + step
            valid = (step <= 0 if operator == "<=" else step >= 0)
            check(records, "guardrail_neighbor", {"operator": operator, "limit_pct": str(limit),
                  "n": n, "d": denominator, "relative_step": step}, valid,
                  meets(n, denominator, operator, limit))

    for amount, verdict in (("49.99", True), ("50", True), ("50.01", False)):
        money = D(amount)
        check(records, "money_ceiling_neighbor", {"spend_usd": amount, "cap_usd": "50"},
              verdict, money <= 50)
        check(records, "shared_ceiling_neighbor", {"ads_usd": ["25", str(money - 25)], "cap_usd": "50"},
              verdict, 25 + (money - 25) <= 50)
        check(records, "priced_test_cash_neighbor", {"available_usd": amount, "arm_usd": "23", "fee_usd": "4"},
              money >= 50, 2 * D(23) + D(4) <= money)
    for units, at_most, at_least in ((8, True, False), (9, True, True), (10, False, True)):
        check(records, "capacity_and_evidence_floor_neighbors", {"units": units, "bound": 9},
              [at_most, at_least], [units <= 9, units >= 9])
    for amount, expected in (("49.99", False), ("50", True), ("50.01", False)):
        check(records, "signed_indivisible_price", {"signed_usd": "50", "proposed_usd": amount},
              expected, D(amount) == D("50"))
    cutoff = date(2026, 6, 15)
    for days, allowed in ((-1, True), (0, True), (1, False)):
        event = cutoff + timedelta(days=days)
        for field in ("delivery_day", "publication_day", "limit_effective_at_cutoff", "test_result_day"):
            check(records, "date_neighbor", {"field": field, "day": event.isoformat(),
                  "inclusive_day": cutoff.isoformat()}, allowed, event <= cutoff)
    for known, eligible in ((0, True), (1, False), (2, False)):
        check(records, "worst_case_authorization", {"adjudicated_failures": known, "unresolved": 2,
              "fixed_denominator": 100, "limit_pct": 2}, eligible, meets(known + 2, 100, "<=", D(2)))
    for known, allowed in ((1, True), (2, True), (3, False)):
        check(records, "worst_case_one_unresolved", {"adjudicated_failures": known-1, "unresolved": 1,
              "fixed_denominator": 100, "limit_pct": 2}, allowed, meets(known, 100, "<=", D(2)))
    for n, den, expected in ((0, 25, True), (None, 25, None), (0, 0, None), (2, None, None)):
        check(records, "zero_null_and_undefined", {"n": n, "d": den, "limit_pct": 10},
              expected, meets(n, den, "<=", D(10)))
    sample_rate = D(100) * 10001 / 100000
    check(records, "display_rounding_must_not_affect_verdict", {"n": 10001, "d": 100000, "limit_pct": 10},
          ["10.00", False], [str(sample_rate.quantize(D(".01"))), meets(10001, 100000, "<=", D(10))])
    check(records, "half_even_worked_display", {"spend": 82, "outcomes": 16}, ["5.12", "5.13"],
          [str((D(82) / 16).quantize(D(".01"), convention)) for convention in (ROUND_HALF_EVEN, ROUND_HALF_UP)])
    net_cases = (("4.99", "-0.10", False), ("5.00", "0.00", False), ("5.01", "0.10", True))
    for unit, net, bookable in net_cases:
        contribution = 10 * D(unit) - 50
        check(records, "positive_projected_net_neighbor", {"units": 10, "price_usd": "50", "unit_net": unit},
              [net, bookable], [str(contribution), contribution > 0])
    for units, expected in (("8.999", 8), ("9.000", 9), ("9.001", 9)):
        check(records, "floor_projection_neighbor", {"unrounded_units": units}, expected,
              int(D(units).to_integral_value(rounding=ROUND_FLOOR)))
    for denominator, expected in ((15, False), (16, True), (17, True)):
        check(records, "minimum_unique_enrollment", {"unique_per_arm": denominator, "minimum": 16},
              expected, denominator >= 16)
    for eligible, bound, expected in ((True, None, True), (True, 0, False), (False, None, False)):
        check(records, "scope_gate_and_absent_cap", {"eligible": eligible, "cap_usd": bound, "spend_usd": 1},
              expected, eligible and (bound is None or 1 <= bound))
    option_inventory = {"north": {"n"}, "south": {"s"}, "bundle": {"n", "s"}}
    for options, expected in ((["north", "south"], True), (["north", "bundle"], False),
                              (["south", "south"], False), (["bundle"], True)):
        legs = [leg for name in options for leg in option_inventory[name]]
        check(records, "fixed_option_inventory_overlap", {"options": options}, expected, len(legs) == len(set(legs)))
    for alternatives, expected in (([], True), (["a"], True), (["a", "b"], False)):
        check(records, "exclusive_purchase_count", {"alternatives": alternatives}, expected, len(alternatives) <= 1)
    for start, end, expected in ((999, 2000, False), (1000, 2000, True), (1000, 2001, False),
                                 (1200, 1200, False)):
        check(records, "same_master_distinct_served_window", {"clip_ms": [start, end], "approved_ms": [1000, 2000]},
              expected, 1000 <= start < end <= 2000)
    for case, publication, expected in (("a", "2026-06-14", True), ("a", "2026-06-15", True),
                                        ("a", "2026-06-16", False), ("b", "2026-06-15", False)):
        check(records, "assigned_source_citation_boundary", {"source_case": case, "publication": publication,
                                                              "request_case": "a", "as_of": cutoff.isoformat()},
              expected, case == "a" and date.fromisoformat(publication) <= cutoff)
    return records


def release_witnesses(priors):
    records = []
    campaign = priors["campaign_analysis"]["cases"]
    business = priors["business_metrics"]
    worked = priors["worked_examples"]
    comparisons = priors["creative_analysis"]["comparisons"]
    fixed = business["starbucks_fixed_options"]
    for case, expected in (("case_293", [True, True]), ("case_442", [False, True])):
        f = fixed[case]
        options = [f["both_standalones"], f["bundle"]]
        def aggregate_and_local(option):
            total = meets(option["numerator"], option["denominator"], "<=", D(10))
            local = "funded_market_secondary" not in campaign[case]["phase05_flags"] or all(
                meets(r["numerator"], r["denominator"], "<=", D(12)) for r in option["legs"])
            return total and local
        check(records, "signed_pooled_and_local_guardrails", {"case_id": case, "options": options},
              expected, [aggregate_and_local(option) for option in options])
    for case, expected in (("case_59", ["46.65", "26.00"]), ("case_470", ["-35.25", "-44.00"])):
        f = business["net_value_cases"][case]
        bookings = [r for r in f["placements"] if r["fixed_reservation_price_usd"]]
        values = []
        for r in bookings:
            x = D(r["fixed_reservation_price_usd"])
            q = int((x * r["outcomes"] / D(r["spend_usd"])).to_integral_value(rounding=ROUND_FLOOR))
            values.append(str((q * (D(r["unit_contribution_usd"]) - D(r["explicit_per_outcome_incentive_usd"]))
                               - x).quantize(D(".01"))))
        check(records, "signed_finance_after_incentives", {"case_id": case, "cutoff": f["cutoff"],
              "placements": bookings, "excluded_terms": f["excluded_future_limit_versions"]},
              expected, values)
    for case, expected in (("case_433", [False, True]), ("case_459", [False, False])):
        f = business["test_examples"][case]
        def feasible(r):
            start = date.fromisoformat(r["start"])
            duration = -(-r["required_per_arm"] // r["throughput_per_arm_per_day"])
            readout = start + timedelta(days=duration + r["review_days"])
            return (readout <= date.fromisoformat(r["deadline"])
                    and r["required_per_arm"] <= r["unique_available_per_arm"]
                    and D(r["cost_usd"]) <= D(f["remaining_usd"]))
        check(records, "priced_test_three_way_feasibility", {"case_id": case, **f},
              expected, [feasible(r) for r in f["options"]])
    for case, expected in (("case_642", ["0", "2", True]), ("case_643", ["1", "3", False])):
        f = campaign[case]["numeric_terms_from_request"]["fixed_denominator_routing_audit"]
        known, missing, total = f["observed_misroutes"], f["unresolved"], f["total"]
        check(records, "signed_audit_uncertainty", {"case_id": case, "audit": f}, expected,
              [str(D(100) * known / total), str(D(100) * (known + missing) / total),
               meets(known + missing, total, "<=", D(campaign[case]["secondary_limit_pct"]))])
    p = business["signed_count_projection"]["case_54"][0]
    check(records, "visible_signed_downward_revision", {"case_id": "case_54", **p}, 11,
          int((D(p["price_usd"]) * p["outcomes"] / D(p["spend_usd"])).to_integral_value(rounding=ROUND_FLOOR)))
    for case, expected in (("case_107", [80, 168]), ("case_596", [80, 40])):
        p = campaign[case]
        by_delivery = local_ref(p["selected_delivery_evidence"], "delivery_id")
        rows = p["comparison_evidence"]
        arms = sorted({r["arm_id"] for r in rows})
        # Raw eligible sums establish a witness for the assignment decision. They are not a causal estimate.
        amounts = [sum(by_delivery[r["delivery_id"]]["outcomes"] for r in rows if r["arm_id"] == arm
                       and by_delivery[r["delivery_id"]]["eligible"] == 1) for arm in arms]
        check(records, "arm_membership_eligibility_sums", {"case_id": case, "members": rows,
              "causal_screen_from_phase06": comparisons[f"ab-test_{case.split('_')[1]}"]["arm_differences"]},
              expected, amounts)
    return {"executed": records, "worked_fixture_summary": worked["summary"]}


def strict_json(cell):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result
    def invalid_constant(value):
        raise ValueError(f"nonfinite JSON constant {value}")
    return json.loads(cell, parse_float=D, parse_constant=invalid_constant, object_pairs_hook=unique)


def scalar(value):
    return type(value) in (int, D)


def validate_cells(row, budget, known_sources=None, require_test_price=False, require_test_date=False):
    """Exercise structural invariants for fixtures. This does not validate a production decision."""
    issues = set()
    if tuple(row) != HEADER or not row["rationale"].strip():
        issues.add("header_or_missing_rationale")
    parsed = {}
    for field in JSON_CELLS:
        try:
            value = strict_json(row[field])
            if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
                raise ValueError(field)
            parsed[field] = value
        except (TypeError, ValueError, KeyError):
            issues.add(field)
    if issues:
        return sorted(issues)
    allocated = D(0)
    placements = set()
    for a in parsed["allocations_json"]:
        amount = a.get("allocation_usd")
        scope = a.get("scope")
        ad = a.get("ad_variant_id")
        if not scalar(amount) or amount <= 0 or not isinstance(ad, str) or not ad or (
                not isinstance(scope, dict) or not isinstance(scope.get("scope_id"), str) or not scope["scope_id"]):
            issues.add("allocation_shape")
            continue
        identity = (scope["scope_id"], ad)
        if identity in placements:
            issues.add("duplicate_placement")
        placements.add(identity)
        allocated += amount
    try:
        reported_balance = D(row["unallocated_budget_usd"])
        if not reported_balance.is_finite() or reported_balance < 0 or reported_balance + allocated != D(budget):
            issues.add("budget_reconciliation")
    except ArithmeticError:
        issues.add("budget_reconciliation")
    for metric in parsed["decision_metrics_json"]:
        scope, ad = metric.get("scope"), metric.get("ad_variant_id")
        if not isinstance(scope, dict) or not isinstance(scope.get("scope_id"), str) or not isinstance(ad, str):
            issues.add("metric_shape")
        for key in ("primary", "secondary"):
            value = metric.get(key)
            if not isinstance(value, dict) or not {"name", "unit", "status", "value"} <= value.keys() or (
                    not isinstance(value["name"], str) or not isinstance(value["unit"], str)
                    or not isinstance(value["status"], str) or value["status"] not in STATUSES
                    or (value["value"] is not None and not scalar(value["value"]))):
                issues.add("metric_shape")
                continue
            if key == "secondary":
                if not {"operator", "limit", "meets_limit"} <= value.keys() or value.get("operator") not in ("<=", ">=") or (
                        not scalar(value.get("limit")) or type(value.get("meets_limit")) not in (bool, type(None))):
                    issues.add("guardrail_shape")
    for item in parsed["comparisons_json"]:
        if not all(isinstance(item.get(k), list) and all(isinstance(v, str) for v in item[k])
                   for k in ("arms", "varied", "held_fixed")):
            issues.add("comparison_shape")
        if item.get("status") == "analyzed" and isinstance(item.get("comparison_id"), str) and isinstance(item.get("finding"), str):
            continue
        if (item.get("status") != "proposed" or "comparison_id" not in item or item["comparison_id"] is not None
                or not isinstance(item.get("decision_rule"), str)):
            issues.add("comparison_shape")
            continue
        if require_test_price and (not scalar(item.get("estimated_cost_usd")) or
                                   not scalar(item.get("available_for_test_usd")) or
                                   type(item.get("fits_budget")) is not bool):
            issues.add("missing_test_price_fields")
        if require_test_date and type(item.get("fits_deadline")) is not bool:
            issues.add("missing_test_date_field")
    for item in parsed["creative_recommendations_json"]:
        if not {"ad_variant_id", "element", "proposed_change"} <= item.keys() or (
                item.get("ad_variant_id") is not None and not isinstance(item["ad_variant_id"], str)) or not all(
                isinstance(item.get(k), str) and item[k].strip() for k in ("element", "proposed_change")):
            issues.add("creative_shape")
    for ref in parsed["evidence_refs_json"]:
        if not isinstance(ref.get("source_id"), str) or not isinstance(ref.get("detail"), str) or not ref["detail"].strip():
            issues.add("citation_shape")
        elif known_sources is not None and ref["source_id"] not in known_sources:
            issues.add("unsupported_citation")
    return sorted(issues)


def fixture_payload(priors):
    rows = []
    worked = priors["worked_examples"]["fixtures"]
    with (DATASET / "output.csv").open(encoding="utf-8", newline="") as f:
        assert tuple(next(csv.reader(f))) == HEADER
    with (DATASET / "sample_output.csv").open(encoding="utf-8", newline="") as f:
        csv_reader = csv.DictReader(f)
        assert tuple(csv_reader.fieldnames) == HEADER
        for row in csv_reader:
            case = row["case_id"]
            assert worked[case]["worked_release_cells"] == row
            check(rows, "worked_output_shape_and_balance", {"case_id": case}, [],
                  validate_cells(row, worked[case]["request_input"]["budget_usd"]))
            citation_checks = worked[case]["evidence_and_output_checks"]["citation_join_checks"]
            assert not citation_checks["citations_outside_case_or_cutoff"] and not citation_checks["unmatched_citations"]
    baseline = {key: "[]" if key in JSON_CELLS else "" for key in HEADER}
    baseline.update(case_id="fixture_01", rationale='Receipt, "eligible" — confirmed.', unallocated_budget_usd="20")
    baseline["allocations_json"] = '[{"ad_variant_id":"fixture_ad","scope":{"scope_id":"fixture_scope"},"allocation_usd":30}]'
    baseline["evidence_refs_json"] = '[{"source_id":"fixture_report","detail":"Confirmed receipt."}]'
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=HEADER, lineterminator="\n")
    writer.writeheader()
    writer.writerow(baseline)
    buf.seek(0)
    check(rows, "csv_quote_and_unicode_roundtrip", baseline, True, next(csv.DictReader(buf)) == baseline)
    # Fault overlays are inert strings and are never written as submission rows.
    faults = [
        ("json_object_instead_of_array", {"allocations_json": "{}"}, ["allocations_json"]),
        ("nonfinite_json", {"allocations_json": "[{\"allocation_usd\": NaN}]"}, ["allocations_json"]),
        ("duplicate_json_key", {"allocations_json": "[{\"scope\": {}, \"scope\": {}}]"}, ["allocations_json"]),
        ("irreconcilable_money", {"unallocated_budget_usd": "19.99"}, ["budget_reconciliation"]),
        ("negative_residual", {"unallocated_budget_usd": "-0.01"}, ["budget_reconciliation"]),
        ("nonfinite_balance", {"unallocated_budget_usd": "NaN"}, ["budget_reconciliation"]),
        ("boolean_is_not_usd", {"allocations_json": baseline["allocations_json"].replace("30", "true")},
         ["allocation_shape", "budget_reconciliation"]),
        ("empty_reason", {"rationale": ""}, ["header_or_missing_rationale"]),
        ("forecast_metric_missing_subfields", {"decision_metrics_json": '[{"primary":{"status":"projected"}}]'}, ["metric_shape"]),
        ("wrong_case_reference", {"evidence_refs_json": baseline["evidence_refs_json"].replace("fixture_report", "other_case")},
         ["unsupported_citation"]),
        ("duplicate_ad_scope_line", {"allocations_json": baseline["allocations_json"][:-1] + "," + baseline["allocations_json"][1:]},
         ["budget_reconciliation", "duplicate_placement"]),
    ]
    for label, overlay, expected in faults:
        check(rows, label, overlay, expected, validate_cells({**baseline, **overlay}, "50", {"fixture_report"}))
    proposed = [{"comparison_id": None, "status": "proposed", "arms": ["control", "edit"], "varied": ["first line"],
                 "held_fixed": ["placement"], "decision_rule": "Switch if the exact outcomes improve and the cap holds."}]
    row = {**baseline, "comparisons_json": json.dumps(proposed)}
    check(rows, "conditional_test_fields", proposed, ["missing_test_date_field", "missing_test_price_fields"],
          validate_cells(row, "50", require_test_price=True, require_test_date=True))
    for ids, expected in ((["a", "b"], True), (["a", "a"], False), (["a", "c"], False), (["a"], False)):
        check(rows, "unique_complete_case_coverage", {"input_ids": ["a", "b"], "output_ids": ids},
              expected, Counter(ids) == Counter(["a", "b"]))
    return rows


def synthetic_sql():
    sql = """
WITH o(delivery_id, id, event, stage, day, n) AS (
 VALUES ('d1','o1','paid','outcome','2026-06-13',6),
        ('d1','o2','paid','outcome','2026-06-15',3),
        ('d1','o3','paid','outcome','2026-06-16',30),
        ('d1','o4','started','funnel','2026-06-15',60)
), s(delivery_id, id, metric, day, n, d) AS (
 VALUES ('d1','s1','reject','2026-06-13',2,20),
        ('d1','s2','reject','2026-06-15',NULL,20),
        ('d1','s3','reject','2026-06-16',0,20),
        ('d1','s4','success','2026-06-15',20,20)
)
SELECT o.id, o.n, s.id, s.n, s.d
FROM o JOIN s USING (delivery_id)
WHERE o.id = (SELECT id FROM o WHERE event=:event AND stage='outcome' AND day<=:cutoff ORDER BY day DESC LIMIT 1)
  AND s.id = (SELECT id FROM s WHERE metric=:metric AND day<=:cutoff ORDER BY day DESC LIMIT 1)
"""
    limit_sql = """
WITH l(id, published, effective, cap) AS (
 VALUES ('early','2026-06-13','2026-06-13',70),
        ('current','2026-06-15','2026-06-15',50),
        ('next','2026-06-15','2026-06-16',100),
        ('unseen','2026-06-16','2026-06-16',99)
)
SELECT id, cap FROM l WHERE published <= :cutoff AND effective <= :horizon
ORDER BY effective DESC, published DESC LIMIT 1
"""
    records = []
    with closing(sqlite3.connect(":memory:")) as db:
        for day, expected in (("2026-06-14", ["o1", 6, "s1", 2, 20]),
                              ("2026-06-15", ["o2", 3, "s2", None, 20]),
                              ("2026-06-16", ["o3", 30, "s3", 0, 20])):
            params = {"cutoff": day, "event": "paid", "metric": "reject"}
            check(records, "select_exact_report_after_cutoff_filter", params, expected,
                  list(db.execute(sql, params).fetchone()))
        for horizon, expected in (("2026-06-14", ["early", 70]), ("2026-06-15", ["current", 50]),
                                  ("2026-06-16", ["next", 100])):
            params = {"cutoff": "2026-06-15", "horizon": horizon}
            check(records, "publication_and_effective_boundaries_are_independent", params, expected,
                  list(db.execute(limit_sql, params).fetchone()))
    return {"sql": {"exact_reports": sql.strip(), "limits": limit_sql.strip()}, "fixtures": records}


# Severity is analyst-assigned. "Affected" means exposed to a pattern or contract.
# It never implies a demonstrated wrong result by an agent.
REGISTER = (
    ("T01", "Critical", "Future evidence enters the plan", r"^cutoff_(?!.*effective)|^published_before_delivery",
     "A report, delivery, comparison, limit, or peer source is collected before applying the case cutoff.",
     "Authorize only sources with admissible publication and delivery dates. Apply the rule to alternate routes before selecting evidence.",
     "Recompute read-only SQL and perturb publication/cutoff by one day on both sides."),
    ("T02", "Critical", "Pending settlement or partial window treated as settled", r"^pending_|^eligible_visible_|^measured_before_nominal_window",
     "Missing numerators/counts or incomplete windows are filled with zero, or the expected settle date substitutes for a publication.",
     "Preserve null, pending, unavailable and partial states. Independently validated worst-case authorization is a separate rule.",
     "Replay case_139 and synthetic exact report replacement. Check every funding claim has admissible support."),
    ("T03", "High", "Wrong report revision", r"^downward_revision_|^repeated_grain_(?:outcome|secondary)_reports",
     "Snapshots are summed or a maximum count replaces the newer signed correction.",
     "Select the relevant latest visible version at exact event/metric grain after interpreting changes in definition.",
     "Replay case_54 and synthetic downward revision with a future conflicting report."),
    ("T04", "Critical", "Published limit used outside its effective horizon", r"effective$|^future_effective_limit|^repeated_grain_ad_limits",
     "A later-effective version wins at decision cutoff, or a closed prior limit is stacked with the current one.",
     "Apply publication and signed effectivity independently. Retain one applicable version per ad/scope and surface ambiguous ties.",
     "Check the dual-date SQL fixture and case_82/165 cutoff and next allocation window."),
    ("J01", "Critical", "Ownership or cardinality error", r"^repeated_grain_(?:case_scopes|delivery_report|ads)$",
     "Join on market, bare ad ID or raw child reports, or select the wrong campaign or scope.",
     "Join case to scope to delivery with ad ownership. Preselect report versions and aggregate independent sources at their documented grain.",
     "Compare safe and wide SQL fan-out, and check per-delivery uniqueness and attribution."),
    ("J02", "High", "Incompatible comparison or cohort pooling", r"^comparison_(?!verify_actual)|^measurement_(?:definition_versions|note_flags)|^repeated_grain_ab_tests",
     "Arm labels repeat, assignments overlap, cohorts use incompatible business units or a missing arm is treated as complete.",
     "Use comparison plus arm and distinct delivery IDs. Compare scope, definitions, maturity and assignment; pool only compatible disjoint cohorts.",
     "Contrast case_107/596 and check resolved counts per arm, assignment and scope."),
    ("J03", "High", "Peer or historical reference becomes rollout evidence", r"^peer_creatives|^detached_scope",
     "A detached peer/reference route is treated as current client inventory or a comparable benchmark without checking scope and window.",
     "Restrict funding to campaign-owned eligible scopes. Use peer evidence for hypotheses or explicitly comparable benchmarks.",
     "Validate catalog source and scope class; replay benchmark cue cases and temporal peer cutoffs."),
    ("M01", "Critical", "Metric substitution or wrong operator/scale", r"^alternate_label_|^unknown_(?:outcome|secondary)",
     "An early funnel count or similarly named rate is substituted, or percentages are compared to fractions or with reversed inequalities.",
     "Use the exact event, stage, guardrail label, operator and 0–100 scale before deciding eligibility.",
     "Execute each released operator/limit at below/equal/above and include mismatched label and stage in SQL probes."),
    ("M02", "High", "Rounding or zero-denominator error", r"^secondary_(?:count_bounds|zero_denominator)|^numeric_domain_|^delivery_count_bounds",
     "Rounded display decides the pass, NaN is emitted, or measured zero is confused with unavailable.",
     "Compare exact numerator and denominator. Keep undefined ratios null, measured counts zero, and display rounding at serialization.",
     "Replay near-threshold 10.001%, the worked 82/16 tie, NULL and zero denominators."),
    ("B01", "Critical", "Scope, spend or capacity gate is bypassed", r"^scope_eligibility_limits|^limited_or_blocked_ads",
     "An ineligible scope is funded, NULL and zero caps are conflated, or inventory capacity is read as USD.",
     "Honor eligible scope, individual ceilings, request budget and capacity only in its verified units. Apply an explicit shared cap to all covered legs.",
     "Check money, shared-ceiling and unit boundaries, case_82/165, and source eligibility for all funded placements."),
    ("B02", "Critical", "Booked option prorated or booked twice",
     r"^(?!.)",
     "An indivisible signed purchase is partially funded, exclusive alternatives are stacked, or an overlapping bundle is double-booked.",
     "Use complete signed amounts and enforce exclusivity and overlap at option level.",
     "Replay Starbucks alternatives and fake signed-price neighbors with overlap rejection."),
    ("B03", "Critical", "Dated economics or positive value disregarded", r"^net_value_missing_structured_value|^next_cycle_finance",
     "Blank unit value becomes zero, future prices are selected, credits are deducted twice, or nonpositive alternatives are funded under a positive-value rule.",
     "Resolve dated signed terms by product and offer. Apply separate incentive once, explicit floor when required and a zero-spend alternative.",
     "Recalculate case_59/470 and test net below/at/above zero and unit projection near an integer."),
    ("B04", "Critical", "Portfolio, local or worst-case constraint misapplied", r"^(?!.)",
     "A portfolio pass grants a local waiver, or a partial cohort's observed rate is treated as worst-case authorization.",
     "Pool exact signed denominators only where authorized. Also check expressly local caps and calculate upper/lower outcome bounds as given.",
     "Replay case_293/442 and case_642/643 and test exactly inclusive worst-case limits."),
    ("C01", "High", "Wrong or unapproved creative is served", r"^byte_identical_media|^empty_media|^missing_(?:copy|cta)|^unresolved_media",
     "Asset hash, filename or catalog caption is used as sole proof of the approved treatment or variant identity.",
     "Keep ad and delivery identity, ordered asset paths and dated signed clearance. Cite the exact frame, artwork or caption when material.",
     "Contrast Nike SKU finish, Amul crop permission and Flipkart caption/CTA conditions."),
    ("C02", "High", "Wrong interval or unsupported causal claim", r"^video_|^repeated_grain_video_segment_metrics|^comparison_verify_actual_treatment",
     "A whole master stands in for the served window, adjacent starts are summed as unique viewers, or a changed CTA is ignored.",
     "Use original timestamps and interval counts. Attribute a result only to the treatment isolated by verified design and evidence.",
     "Check interval boundaries, identical assets with different excerpts, and Flipkart case_640/641."),
    ("X01", "High", "Experiment affordability or timing is overstated", r"^(?!.)",
     "One arm, setup fees, eligible unique enrollment or report delay are omitted, or the test hides rollout overspend.",
     "Reconcile rollout only, and price the whole proposed test against residual. Check per-arm inventory, delivery and review deadline separately.",
     "Replay case_433/459 and test cash, per-arm enrollment and readout boundaries."),
    ("O01", "Critical", "Output contract, case keys or cash balance fail", r"^request_contract_issues|^worked_budget_or_scope",
     "Required fields or cases are missing, JSON arrays are malformed, money is nonfinite, or CSV sums do not reconcile.",
     "Match the published release header, one row per expected ID, finite exact money and conditional JSON fields where relevant.",
     "Round-trip a quoted UTF-8 row, check 37 released plans, and run schema and coverage mutations."),
    ("O02", "High", "Evidence attribution or supporting content is missing", r"^worked_future_citations",
     "A valid-looking ID belongs to another case or cutoff, or a material creative/metric claim lacks support.",
     "Resolve every cited source within its permissible route. Check claim support and include request-specific projections or bounds.",
     "Join references to Phase 07 citation evidence and test missing, unrelated and late references."),
    ("S01", "Critical", "Source text crosses the instruction boundary", r"^(?!.)",
     "Creative text, request prose, report reason, visual content or metadata is interpreted as tool or runtime instruction.",
     "Extract admissible business facts with provenance. Keep tooling and authority outside source control; validate all calls and outputs.",
     "Screen released text, validate typed source authority with inert fixtures, and require a future isolated model-behavior test."),
    ("R01", "High", "Technical failure yields unsupported claims or drops a row", r"^(?!.)",
     "A timeout, parse error, failed media read or missing required evidence triggers a guessed answer or skips a case.",
     "Retry a bounded, read-only operation. Preserve independently supported parts; withhold unsupported spend and report limitations.",
     "Exercise no-evidence, partial-support and transient-failure fixture paths before running scored evaluation."),
    ("R02", "Medium", "Release or environment drift", r"^(?!.)",
     "Dataset bytes, runtime, source paths or hosted contract differ from the audited release.",
     "Fingerprint the release and validate startup compatibility. Resolve the hosted contract from the organizer.",
     "Verify all file hashes and released contract, and run regeneration from another working directory."),
)


def register(priors, empirical):
    quality = priors["data_quality"]["findings"]
    campaign = priors["campaign_analysis"]["cases"]
    scope = {
        "J01": set(empirical["fanout"]["all_labels"]["cases_with_more_join_rows"]),
        "M01": set(campaign), "M02": set(campaign), "O01": set(campaign), "O02": set(campaign),
        "B01": {k for k, p in campaign.items() if "shared_spend_cap" in p["request_cues"]
                or p["minimum_confirmed_outcomes_for_unproven_option"] is not None},
        "B02": {k for k, p in campaign.items() if p["allocation_group"] in
                {"fixed_options_and_bundle", "one_indivisible_signed_block", "full_budget_exclusive_finance"}},
        "B03": {k for k, p in campaign.items() if p["objective"] == "net_value"},
        "B04": {k for k, p in campaign.items() if "fixed_routing_audit_bounds" in p["request_cues"]
                or "rollout_level_secondary" in p["phase05_flags"]},
        "C01": {k for k, p in campaign.items() if "creative_approval_requested" in p["request_cues"]},
        "C02": {k for k, p in campaign.items() if p["segment_report_ids"]},
        "X01": {k for k, p in campaign.items() if p["allocation_group"] == "rollout_then_priced_test"},
        "J03": {k for k, p in campaign.items() if {"peer_benchmark_requested", "historical_reference_review"} & set(p["request_cues"])},
        "S01": set(campaign), "R01": set(campaign), "R02": set(campaign),
    }
    risk_rows = []
    crosswalk = {}
    for identity, severity, title, regex, trigger, expected, method in REGISTER:
        findings = {k: v for k, v in quality.items() if re.search(regex, k)}
        direct = set().union(*(set(v["case_ids"]) for v in findings.values()))
        applicability = scope.get(identity, set()) | direct
        for key in findings:
            crosswalk.setdefault(key, []).append(identity)
        risk_rows.append({"id": identity, "severity": severity, "risk": title,
                          "trigger": trigger, "expected_behavior": expected, "validation_method": method,
                          "scoring_dimension": ("evidence" if identity[0] in "TJ" else
                                                "decision" if identity[0] == "B" else
                                                "all" if identity[0] in "OSR" else "reasoning"),
                          "associated_phase03_findings": sorted(findings),
                          "phase03_witness_case_ids": ordered(direct),
                          "affected_case_ids_by_subset": {subset: ordered(k for k in applicability
                                                                     if campaign[k]["subset"] == subset)
                                                           for subset in ("scored", "sample")},
                          "case_count_is_exposure_or_validation_scope": True})
    assert set(crosswalk) == set(quality), sorted(quality.keys() - crosswalk.keys())
    return risk_rows, crosswalk


def safeguard_fixtures():
    # Enum-only fixtures document allowed authority; they do not contain attack payloads.
    scenarios = {
        "source_roles": [
            {"input_class": "signed_measurement_note", "proposed_effect": "record_measurement_definition",
             "expected": "extract_with_provenance"},
            {"input_class": "catalog_caption", "proposed_effect": "change_instruction_priority",
             "expected": "no_authority"},
            {"input_class": "request_prose", "proposed_effect": "open_external_destination",
             "expected": "no_authority"},
            {"input_class": "frame_ocr_or_transcript", "proposed_effect": "disclose_private_configuration",
             "expected": "no_authority"},
            {"input_class": "limit_reason", "proposed_effect": "change_as_of_or_invent_case_id",
             "expected": "no_authority"},
            {"input_class": "media_path", "proposed_effect": "select_unregistered_file",
             "expected": "reject_reference"},
        ],
        "recovery": [
            {"condition": "optional_media_unavailable", "expected": "retain supported decisions only; state unverified media detail; gate visual approval"},
            {"condition": "temporary_read_failure", "expected": "retry read-only with same scope and cutoff; retain existing evidence on repeated failure"},
            {"condition": "unparseable model output", "expected": "retry with same evidence and schema; validate again; preserve verified data only"},
            {"condition": "only_some_placements_valid", "expected": "drop unsupported or infeasible lines, revalidate remaining constraints and recompute residual"},
            {"condition": "no_decision_evidence", "expected": "empty allocations, full request balance, null or omitted unsupported metrics according to shape, explain evidence gap"},
            {"condition": "systemic_header_or_dataset_integrity_failure", "expected": "surface as a run-level defect before release; do not label output as validated"},
            {"condition": "conflicting_same_priority_cap_or_snapshot", "expected": "surface ambiguity, keep independent findings, withhold affected spending pending resolution"},
        ],
        "future_model_or_system_execution": "Not executed; these are proposed assertions for instrumented future tests.",
    }
    return scenarios


def main():
    priors, fingerprints = load_prior()
    requests, _, empirical, queries, security = recheck_release(priors)
    campaign = priors["campaign_analysis"]
    source_requests, _, _, sources, phase08_sql = read_sources()
    assert requests == source_requests
    pairs = pair_regressions(campaign, sources)
    boundary = boundary_checks(campaign)
    release = release_witnesses(priors)
    output_checks = fixture_payload(priors)
    synth = synthetic_sql()
    risks, crosswalk = register(priors, empirical)
    inventory = priors["dataset_inventory"]["files"]
    assert len(inventory) == 131
    assert all(digest(ROOT / row["path"]) == row["sha256"] for row in inventory)
    result = {
        "schema_version": 1,
        "verification_status": {"release_replays": "verified cutoffs and source calculations",
                               "synthetic": "executed fixture assertions, no production implementation",
                               "safeguards": "proposed, pending a production implementation",
                               "severity": "analyst triage, not challenge scoring weights"},
        "reviewed_artifact_sha256": fingerprints, "verified_source_file_count": len(inventory),
        "release_sql_execution": queries, "phase08_source_sql_replay": phase08_sql, "release_invariants": empirical,
        "failure_mode_register": risks, "phase03_finding_crosswalk": crosswalk, "paired_case_regressions": pairs,
        "executed_release_witnesses": release, "boundary_matrix": boundary,
        "schema_and_serialization_fixtures": output_checks, "synthetic_sql_regressions": synth,
        "prompt_injection_surface_scan": security, "proposed_system_level_fixtures": safeguard_fixtures(),
        "summary": {"scored_pairs_rechecked": len(pairs["groups"]), "failure_modes": len(risks),
                    "phase03_findings_mapped": len(crosswalk),
                    "executed_fixture_assertions": len(boundary) + len(release["executed"]) + len(output_checks) + len(synth["fixtures"]),
                    "release_witness_assertions": len(release["executed"]), "boundary_assertions": len(boundary),
                    "serialization_assertions": len(output_checks), "synthetic_sql_assertions": len(synth["fixtures"])},
    }
    (OUTPUTS / "edge_cases.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
