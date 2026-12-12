"""Independently replay worked-example arithmetic and build offline regression fixtures."""

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from business_metrics import (
    decimal, divide, historical_values, latest_applicable, meets, observed_primary, sample_audit,
)
from data_quality import KEYS, group, read_csv
from data_relationships import (
    COMPARISON, LIMIT_VERSIONS, OWNERSHIP, PEERS, PEER_REPORTS, SAFE, VIDEO,
    bootstrap, file_edges, worked_validation,
)


ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "dataset"
OUTPUT = ROOT / "analysis/outputs/worked_examples.json"
HEADER = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)
JSON_CELLS = [key for key in HEADER if key.endswith("_json")]

SCOPE_SQL = """
SELECT s.* FROM case_scopes.case_scopes s
JOIN requests q ON q.case_id = s.case_id
WHERE q.subset = 'sample' ORDER BY q.case_id, s.scope_id
"""
VISIBLE_EVENTS = """
SELECT q.case_id, d.scope_id, d.delivery_id, d.ad_id, o.report_id, o.event, o.stage,
       o.count, o.reported_on
FROM requests q
JOIN case_scopes.case_scopes s ON s.case_id = q.case_id
JOIN delivery_report.delivery_report d ON d.scope_id = s.scope_id AND d.delivery_date <= q.as_of
JOIN ads.ads a ON a.ad_id = d.ad_id AND a.campaign_id = q.campaign_id AND a.ad_source = 'campaign'
JOIN outcome_reports.outcome_reports o ON o.delivery_id = d.delivery_id AND o.reported_on <= q.as_of
WHERE q.subset = 'sample'
ORDER BY q.case_id, d.delivery_id, o.event, o.reported_on, o.report_id
"""


def read_prior(name):
    return json.loads((ROOT / "analysis/outputs" / f"{name}.json").read_text(encoding="utf-8"))


def observed_output_schema(worked):
    types, objects = defaultdict(Counter), defaultdict(Counter)
    array_sizes, enumerations = defaultdict(Counter), defaultdict(Counter)

    def visit(path, value):
        label = {type(None): "null", bool: "boolean", int: "integer", float: "number",
                 str: "string", list: "array", dict: "object"}[type(value)]
        types[path][label] += 1
        if isinstance(value, dict):
            objects[path].update(value.keys())
            for key, item in value.items():
                visit(f"{path}.{key}", item)
        elif isinstance(value, list):
            array_sizes[path][len(value)] += 1
            for item in value:
                visit(path + "[]", item)
        elif path.rsplit(".", 1)[-1] in {"status", "operator", "unit", "meets_limit"}:
            enumerations[path][json.dumps(value)] += 1

    compact = Counter()
    for row in worked:
        for key in JSON_CELLS:
            value = json.loads(row[key])
            visit(key, value)
            assert isinstance(value, list) and all(isinstance(i, dict) for i in value)
            compact[key] += json.dumps(value, ensure_ascii=False, separators=(",", ":")) == row[key]
    raw = (DATASET / "sample_output.csv").read_bytes()
    assert raw.decode("utf-8")
    return {
        "csv_columns": HEADER,
        "csv_scalar_logical_types": {"case_id": "string", "unallocated_budget_usd": "nonnegative decimal",
                                     "rationale": "string"},
        "published_metric_statuses": ["confirmed", "pending", "unavailable", "partial_window", "projected"],
        "published_comparison_statuses": ["analyzed", "proposed"],
        "observed_json_types": dict(types),
        "observed_object_fields": {
            path: {"object_count": types[path]["object"],
                   "always_present_in_sample": sorted(key for key, n in fields.items() if n == types[path]["object"]),
                   "sometimes_present_in_sample": sorted(key for key, n in fields.items() if n != types[path]["object"]),
                   "presence_counts": dict(fields)}
            for path, fields in sorted(objects.items())
        },
        "observed_array_size_counts": dict(array_sizes),
        "observed_enum_counts": dict(enumerations),
        "format_observations": {
            "utf8_bom": raw.startswith(b"\xef\xbb\xbf"), "lf_count": raw.count(b"\n"),
            "cr_count": raw.count(b"\r"), "compact_cells_by_column": dict(compact),
            "records": len(worked),
        },
        "contract_sources": [
            "README.md#output", "problem_statement.md#required-output", "dataset/output_json.md",
            "dataset/output.csv", "SUBMISSION.md#output-csv",
        ],
        "conditional_fields": {
            "decision_metrics_json[].primary": ["name", "value", "unit", "status"],
            "decision_metrics_json[].secondary": ["name", "value", "unit", "status", "operator", "limit", "meets_limit"],
            "comparisons_json[].analyzed": ["status", "comparison_id", "arms", "varied", "held_fixed", "finding"],
            "comparisons_json[].proposed": ["status", "comparison_id", "arms", "varied", "held_fixed", "decision_rule"],
            "comparisons_json[].when_priced": ["estimated_cost_usd", "available_for_test_usd", "fits_budget"],
            "comparisons_json[].when_result_deadline_given": ["fits_deadline"],
            "creative_recommendations_json[].material_specific_detail": ["reference", "evidence_refs_json link"],
        },
        "phase_00_live_overview_disagreement": {
            "observed_four_column_aliases": {
                "allocations_json": "allocation_plan_json", "decision_metrics_json": "metrics_json",
                "creative_recommendations_json": "creative_changes_json", "comparisons_json": "comparison_json",
            },
            "state": "previously observed in Phase 00; hosted validator behavior remains unverified",
        },
    }


def candidate_profile(request, scoped_rows, scopes, limits):
    case = request["case_id"]
    rows = []
    for (scope_id, ad_id), history in sorted(group(scoped_rows, "scope_id", "ad_id").items()):
        scope = scopes[scope_id]
        source = historical_values(history)
        limit = latest_applicable(limits.get((case, scope_id, ad_id), []), request["as_of"])
        cap = decimal(scope["max_spend_usd"])
        ad_cap = decimal(limit["max_spend_usd"]) if limit else None
        capacity = limit["remaining_capacity"] if limit else None
        secondary_pass = meets(source["numerator"], source["denominator"], request["secondary_operator"],
                               decimal(request["secondary_limit_pct"]))
        observed = observed_primary(request["objective"], source, decimal(request["outcome_value_usd"]),
                                    decimal(request["incentive_cost_usd"]))
        priority = observed
        if request["objective"] == "net_value":
            priority = divide(observed, source["spend_usd"])
        exclusions = []
        if scope["eligible"] != 1:
            exclusions.append("scope_ineligible")
        if cap == 0:
            exclusions.append("zero_scope_cap")
        if ad_cap == 0:
            exclusions.append("zero_ad_cap")
        if capacity == 0:
            exclusions.append("zero_remaining_capacity")
        if secondary_pass is False:
            exclusions.append("secondary_limit_failed")
        if secondary_pass is None:
            exclusions.append("secondary_pending" if source["secondary_pending"] else "secondary_unavailable")
        if priority is None:
            exclusions.append("primary_undefined")
        if request["objective"] == "net_value" and observed is not None and observed <= 0:
            exclusions.append("nonpositive_observed_net")
        rows.append({
            "scope_id": scope_id, "ad_id": ad_id, "scope_region": scope["region"], "scope_eligible": scope["eligible"] == 1,
            "scope_cap_usd": cap, "ad_cap_usd": ad_cap, "limit_id": limit["limit_id"] if limit else None,
            "remaining_capacity": capacity, "limit_reason": limit["reason"] if limit else None,
            "observed_primary": observed, "audit_priority": priority, "secondary_pass": secondary_pass,
            "secondary_percent": divide(100 * source["numerator"] if source["numerator"] is not None else None,
                                        source["denominator"]),
            "exclusions": exclusions, **source,
        })
    return rows


def priority_key(candidate, objective, absolute_net=False):
    amount = candidate["observed_primary"] if absolute_net else candidate["audit_priority"]
    return (amount if objective == "cost_per_outcome" else -amount, candidate["scope_id"], candidate["ad_id"])


def replay_budget(request, candidates, absolute_net=False):
    """A test-only replay of the observed sample rule, using only independent input evidence."""
    ordered = sorted((r for r in candidates if not r["exclusions"]),
                     key=lambda r: priority_key(r, request["objective"], absolute_net))
    budget = decimal(request["budget_usd"])
    remaining = budget
    scope_used = defaultdict(Decimal)
    allocations = []
    for c in ordered:
        scope = c["scope_id"]
        scope_cap = c["scope_cap_usd"]
        ad_cap = c["ad_cap_usd"]
        bounds = [remaining]
        if scope_cap is not None:
            bounds.append(scope_cap - scope_used[scope])
        if ad_cap is not None:
            bounds.append(ad_cap)
        amount = min(bounds)
        if amount <= 0:
            continue
        allocations.append({
            "scope_id": scope, "ad_variant_id": c["ad_id"], "allocation_usd": amount,
            "delivery_ids": c["delivery_ids"], "outcome_report_ids": c["outcome_report_ids"],
            "secondary_report_ids": c["secondary_report_ids"], "limit_id": c["limit_id"],
            "binding_bounds": [
                label for label, value in (("budget_remaining", remaining),
                                           ("scope_headroom", scope_cap - scope_used[scope] if scope_cap is not None else None),
                                           ("ad_cap", ad_cap))
                if value == amount
            ],
        })
        scope_used[scope] += amount
        remaining -= amount
    return allocations, remaining


def allocation_signature(items):
    return [(r.get("scope_id") or r["scope"]["scope_id"], r["ad_variant_id"], decimal(r["allocation_usd"])) for r in items]


def funnel_by_delivery(events):
    latest = {}
    for row in events:
        latest[(row["case_id"], row["delivery_id"], row["event"])] = row
    return group(latest.values(), "case_id", "scope_id", "ad_id")


def candidate_diagnostics(request, candidates, actual):
    objective = request["objective"]
    alternatives = {k: rows for (k,), rows in group(candidates, "scope_id").items()}
    by_key = {(r["scope_id"], r["ad_id"]): r for r in candidates}
    funded = []
    for scope, ad, amount in actual:
        row = by_key[(scope, ad)]
        local = alternatives[scope]
        # Deliberately omit all guardrails from this counterfactual ranking.
        ranked = sorted((r for r in local if r["audit_priority"] is not None),
                        key=lambda r: priority_key(r, objective))
        raw = ranked[0]
        funded.append({
            "scope_id": scope, "ad_id": ad, "historical_spend_usd": row["spend_usd"],
            "qualifying_outcomes": row["outcomes"], "primary": row["observed_primary"],
            "secondary_numerator": row["numerator"], "secondary_denominator": row["denominator"],
            "secondary_percent": row["secondary_percent"], "planned_usd": amount,
            "nearest_primary_only_leader": {
                "ad_id": raw["ad_id"], "raw_primary": raw["observed_primary"],
                "same_as_funded": raw["ad_id"] == ad, "why_unfundable_if_applicable": raw["exclusions"],
            },
        })
    funded_pairs = {(s, a) for s, a, _ in actual}
    feasible_outside = [
        {"scope_id": r["scope_id"], "ad_id": r["ad_id"], "priority": r["audit_priority"]}
        for r in candidates if not r["exclusions"] and (r["scope_id"], r["ad_id"]) not in funded_pairs
    ]
    reasons = Counter(reason for row in candidates for reason in row["exclusions"])
    return funded, feasible_outside, dict(reasons)


def cite_coverage(citations, expected, scopes_by_id):
    cited_ids = {r["source_id"] for r in citations}
    by_allocation = []
    for row in expected:
        found = {
            "delivery": sorted(set(row["delivery_ids"]) & cited_ids),
            "primary_report": sorted(set(row["outcome_report_ids"]) & cited_ids),
            "secondary_report": sorted(set(row["secondary_report_ids"]) & cited_ids),
            "scope": row["scope_id"] in cited_ids, "case_ad": row["ad_variant_id"] in cited_ids,
            "limit": row["limit_id"] in cited_ids if row["limit_id"] else None,
        }
        by_allocation.append({
            "scope_id": row["scope_id"], "market": scopes_by_id[row["scope_id"]]["region"],
            "ad_id": row["ad_variant_id"], "expected_applicable_limit": row["limit_id"], "found": found,
        })
    return by_allocation


def coverage_gaps(business, quality, creative, worked):
    cases = business["cases"]
    scored = {k for k, r in cases.items() if r["subset"] == "scored"}
    sample = set(worked)

    def split(ids):
        return {"scored_case_ids": sorted(scored & ids), "sample_case_ids": sorted(sample & ids)}

    alloc = {r["allocation_requirement"] for r in cases.values()}
    secondary = {r["secondary_metric"] for r in cases.values()}
    pairs = {(r["secondary_metric"], r["secondary_operator"]) for r in cases.values()}
    labels = {
        "allocation_groups": {a: split({k for k, r in cases.items() if r["allocation_requirement"] == a})
                              for a in sorted(alloc)},
        "secondary_labels": {a: split({k for k, r in cases.items() if r["secondary_metric"] == a})
                             for a in sorted(secondary)},
        "secondary_label_operator_pairs": {
            f"{label} {operator}": split({k for k, r in cases.items() if
                                         (r["secondary_metric"], r["secondary_operator"]) == (label, operator)})
            for label, operator in sorted(pairs)
        },
    }
    structural = {
        key: split(set(quality["findings"][key]["case_ids"]))
        for key in ("net_value_missing_structured_value", "future_effective_limit",
                    "downward_revision_outcome_reports", "downward_revision_secondary_reports",
                    "comparison_overlap_explicit", "alternate_label_secondary_reports",
                    "comparison_scope_dimensions_differ")
    }
    by_comparison_feature = {
        "multiple_deliveries_in_arm": split({r["case_id"] for r in creative["comparisons"].values()
                                              if any(len(a) > 1 for a in r["arms"].values())}),
        "same_master_different_windows": split({r["case_id"] for r in creative["comparisons"].values()
                                                if r["arm_differences"]["reported_window_envelope"]
                                                and not r["arm_differences"]["ordered_asset_content"]}),
        "visible_crop_clearance_or_locked_crop": split({k for k, r in cases.items()
                                                        if "top 76%" in r["question"] or (
                                                            "no alternate artwork, crop" in r["question"].casefold()
                                                        )}),
        "priced_test_with_timing_language": split({k for k, r in cases.items()
                                                   if r["allocation_requirement"] == "rollout_then_priced_test"
                                                   and "test_feasibility_review_date" in r["flags"]}),
        "priced_test_with_explicit_result_date_screen": split({k for k, r in cases.items()
                                                               if r["allocation_requirement"] == "rollout_then_priced_test"
                                                               and re.search(r"January 31|February 25", r["question"])}),
        "integer_outcomes_or_funding_floor": split({k for k, r in cases.items()
                                                    if "explicit_whole_outcome_projection" in r["flags"]
                                                    or "minimum_confirmed_outcomes" in r["flags"]}),
    }
    return {**labels, "structural_cases": structural, "comparison_feature_cases": by_comparison_feature}


def repro_cases(worked, requests, scopes, safe, limits, events, metrics, validation, creative):
    safe_by_case = group(safe, "case_id")
    raw_events = funnel_by_delivery(events)
    fixtures = {}
    for row in sorted(worked, key=lambda r: int(r["case_id"].split("_")[1])):
        case = row["case_id"]
        request = requests[case]
        previous = validation["by_case"][case]
        candidates = candidate_profile(request, safe_by_case[(case,)], scopes, limits)
        expected_cells = {k: json.loads(v) if k in JSON_CELLS else v for k, v in row.items()}
        amounts, unallocated = replay_budget(request, candidates)
        published = allocation_signature(expected_cells["allocations_json"])
        actual = allocation_signature(amounts)
        funded, feasible_outside, exclusions = candidate_diagnostics(request, candidates, actual)
        total_budget = decimal(request["budget_usd"])
        budget_status = "zero_rollout" if not actual else "full" if unallocated == 0 else "partial"
        for item in candidates:
            item["visible_event_snapshots"] = [
                {"source_id": event["report_id"], "delivery_id": event["delivery_id"], "event": event["event"],
                 "count": event["count"], "reported_on": event["reported_on"], "stage": event["stage"]}
                for event in raw_events.get((case, item["scope_id"], item["ad_id"]), [])
                if event["stage"] == "funnel"
            ]
        ordered_experiment = None
        if request["objective"] == "net_value":
            alternative, alternate_unallocated = replay_budget(request, candidates, absolute_net=True)
            ordered_experiment = {
                "scope_ad_amounts": allocation_signature(alternative), "unallocated": alternate_unallocated,
                "changes_funded_amounts": sorted(allocation_signature(alternative)) != sorted(actual),
            }
        largest_observed = max((r["outcomes"] for r in candidates if r["outcomes"] is not None), default=None)
        fixtures[case] = {
            "request_input": request,
            "worked_release_cells": row,
            "worked_expected": expected_cells,
            "cutoff_evidence": {
                "candidates": candidates,
                "creative_observations": creative["cases"][case]["focused_interpretation"],
                "segment_ids": creative["cases"][case]["visible_segment_report_ids"],
            },
            "independent_replay": {
                "budget_status": budget_status, "planned_total_usd": total_budget - unallocated,
                "unallocated_usd": unallocated, "allocations": amounts,
                "all_ad_scope_amounts_match": sorted(actual) == sorted(published),
                "array_order_matches": actual == published,
                "unallocated_matches": unallocated == decimal(row["unallocated_budget_usd"]),
                "candidate_diagnostics": funded, "clearing_unfunded_options": feasible_outside,
                "candidate_exclusion_counts": exclusions, "absolute_net_counterfactual": ordered_experiment,
                "largest_observed_qualifying_count_candidates": [{
                    k: r[k] for k in ("scope_id", "ad_id", "outcomes", "outcome_report_ids", "exclusions")
                } for r in candidates if largest_observed is not None and r["outcomes"] == largest_observed],
                "metric_rows": metrics[case]["metrics"],
            },
            "evidence_and_output_checks": {
                "citation_join_checks": previous,
                "funded_source_presence": cite_coverage(expected_cells["evidence_refs_json"], amounts, scopes),
                "observed_rationale_word_count": len(row["rationale"].split()),
                "creative_count": len(expected_cells["creative_recommendations_json"]),
                "comparison_statuses": [c["status"] for c in expected_cells["comparisons_json"]],
            },
        }
    return fixtures


def pattern_index(fixtures):
    patterns = defaultdict(list)
    for case, fixture in fixtures.items():
        replay = fixture["independent_replay"]
        metrics = replay["metric_rows"]
        checks = fixture["evidence_and_output_checks"]
        patterns[replay["budget_status"]].append(case)
        for flag, condition in (
            ("unconstrained_local_leader_differs", any(
                not r["nearest_primary_only_leader"]["same_as_funded"] for r in replay["candidate_diagnostics"])),
            ("observed_pending_guardrail", any(r["calculated"]["secondary_status"] == "pending" for r in metrics)),
            ("funded_zero_guardrail", any(r["secondary_numerator"] == 0 for r in replay["candidate_diagnostics"])),
            ("explicit_scope_zero_cap", "zero_scope_cap" in replay["candidate_exclusion_counts"]),
            ("explicit_ad_zero_cap", "zero_ad_cap" in replay["candidate_exclusion_counts"]),
            ("multi_ad_shared_scope_spending", len(replay["allocations"]) >
             len({x["scope_id"] for x in replay["allocations"]})),
            ("observed_proposed_comparison", "proposed" in checks["comparison_statuses"]),
            ("observed_analyzed_comparison", "analyzed" in checks["comparison_statuses"]),
            ("observed_creative_recommendation", checks["creative_count"] > 0),
        ):
            if condition:
                patterns[flag].append(case)
    return dict(patterns)


def auxiliary_checks(fixtures, validated, video):
    # Explicitly selected golden examples for prose arithmetic, never inputs to the replay.
    evidence = {
        (case, row["scope_id"], row["ad_id"]): row
        for case, fixture in fixtures.items() for row in fixture["cutoff_evidence"]["candidates"]
    }
    high_chicago = evidence[("case_03", "scope_76", "ad_08")]
    northeast = evidence[("case_11", "scope_17", "ad_48")]
    tests = {}
    for case in ("case_636", "case_637"):
        fixture = fixtures[case]
        quote = re.search(r"\$(\d+)(?: of media for each arm|-per-arm minimum)", fixture["request_input"]["question"])
        fee = Decimal(quote[1])
        remaining = fixture["independent_replay"]["unallocated_usd"]
        declared = [r for r in fixture["worked_expected"]["comparisons_json"] if r["status"] == "proposed"][0]
        assert (declared["estimated_cost_usd"], declared["available_for_test_usd"], declared["fits_budget"]) == (
            2 * fee, remaining, remaining >= 2 * fee
        )
        tests[case] = {
            "per_arm_usd": fee, "test_total_usd": 2 * fee, "after_rollout_usd": remaining,
            "equal_arm_affordability_usd": remaining / 2, "headroom_usd": remaining - 2 * fee,
            "fits_budget": remaining >= 2 * fee,
        }
    puma = []
    for (market,), candidates in sorted(group(
        (r for r in fixtures["case_22"]["cutoff_evidence"]["candidates"] if r["scope_eligible"]), "scope_region"
    ).items()):
        installs = [
            (f["count"], r["ad_id"], f["source_id"], r["exclusions"])
            for r in candidates for f in r["visible_event_snapshots"]
            if f["event"] == "attributed_new_app_install" and f["count"] is not None
        ]
        count, ad, report, exclusions = max(installs)
        puma.append({"market": market, "install_leader": ad, "installs": count,
                     "funnel_report_id": report, "funding_exclusions": exclusions})
    return {
        "case_03_maximum_adverse_events_in_chicago": {
            "reviewed": high_chicago["denominator"], "limit_percent": 6,
            "max_count": 6 * high_chicago["denominator"] // 100,
            "report_ids": high_chicago["secondary_report_ids"],
            "worked_response": "The provided rationale gives actual 4/23 and the 6% limit, without stating the integer allowance.",
        },
        "case_11_volume_leader_gap": {
            "observed_percent": northeast["secondary_percent"], "floor_percent": 92,
            "shortfall_percentage_points": 92 - northeast["secondary_percent"],
            "report_ids": northeast["secondary_report_ids"],
            "worked_response": "The provided rationale gives both percentages and omits the explicit difference.",
        },
        "case_34_engagement": [
            {"segment_id": r["segment_report_id"], "cta_clicks": r["cta_clicks"],
             "starts": r["playbacks_at_start"], "cta_clicks_per_100_starts": divide(
                 100 * r["cta_clicks"], r["playbacks_at_start"]
             )}
            for r in video if r["case_id"] == "case_34"
            and r["segment_report_id"] in ("video-segment_443", "video-segment_473")
        ],
        "completed_comparisons": validated["reproduced_analyzed_arms"],
        "test_budgets": tests,
        "case_22_install_leaders": puma,
    }


def main():
    business = read_prior("business_metrics")
    quality = read_prior("data_quality")
    creative = read_prior("creative_analysis")
    source_header, worked = read_csv("sample_output.csv")
    template_header, template_rows = read_csv("output.csv")
    assert tuple(source_header) == tuple(template_header) == HEADER and not template_rows
    schema = observed_output_schema(worked)
    sql_log = {}
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests, briefs, facts = bootstrap(db)

        def read(name, sql):
            rows = [dict(row) for row in db.execute(sql)]
            sql_log[name] = {"query": sql.strip(), "rows": len(rows)}
            return rows

        tables = {table: read(table, f"SELECT * FROM {table}.{table} ORDER BY {', '.join(key)}")
                  for table, key in KEYS.items()}
        file_edges(tables, requests, briefs, facts)
        safe = read("visible_ranked_reports", SAFE)
        versions = read("as_of_visible_limit_versions", LIMIT_VERSIONS)
        comparisons = read("visible_comparison_memberships", COMPARISON)
        video = read("visible_segments", VIDEO)
        events = read("sample_visible_outcome_snapshots", VISIBLE_EVENTS)
        read("visible_peer_candidates", PEERS)
        read("visible_peer_reports", PEER_REPORTS)
        scopes = {r["scope_id"]: r for r in read("case_linked_sample_scopes", SCOPE_SQL)}
        owner = {"delivery": read("delivery_ownership", OWNERSHIP["delivery"])}
    validation = worked_validation(tables, safe, comparisons, owner, requests)
    limits = group(versions, "case_id", "scope_id", "ad_id")
    audited_metrics = sample_audit(requests, group(safe, "case_id", "scope_id", "ad_id"), scopes, limits)
    fixtures = repro_cases(worked, requests, scopes, safe, limits, events, audited_metrics, validation, creative)
    patterns = pattern_index(fixtures)
    result = {
        "fixture_version": 1,
        "fixture_scope": "Sample regression only. Exact CSV cell strings and published optional fields are preserved.",
        "fixture_comparison_policies": {
            "structural": "Parse required CSV columns and each nested array/object; enforce published rules separately from observed keys.",
            "semantic": "Compare funded (scope, ad, amount) triples and exact decimal balance; compare array order only when requested.",
            "metric": "Compare independently recalculated values, status, units, sign of guardrail, and valid evidence IDs.",
            "narrative": "Check requested calculations, exclusions, test feasibility, and source-backed claims; wording can vary.",
            "snapshot": "Exact worked cells are retained as a formatting and drift fixture, not a production decision rule.",
        },
        "source_fingerprints": {
            name: hashlib.sha256((DATASET / name).read_bytes()).hexdigest()
            for name in ("sample_marketing_requests.csv", "sample_output.csv", "output.csv", "output_json.md")
        },
        "schema": schema, "fixtures": fixtures, "pattern_index": patterns,
        "worked_creative_reference_validation": validation["creative_references"],
        "supplemental_calculation_checks": auxiliary_checks(fixtures, validation, video),
        "scenario_coverage": coverage_gaps(business, quality, creative, fixtures),
        "executed_sql": sql_log,
        "summary": {
            "worked_cases": len(fixtures),
            "allocations_independently_replayed": sum(len(r["independent_replay"]["allocations"]) for r in fixtures.values()),
            "cases_matching_allocation_pairs_amounts": sum(
                r["independent_replay"]["all_ad_scope_amounts_match"] for r in fixtures.values()
            ),
            "cases_matching_array_order": sum(r["independent_replay"]["array_order_matches"] for r in fixtures.values()),
            "cases_matching_unallocated_budget": sum(r["independent_replay"]["unallocated_matches"] for r in fixtures.values()),
            "metrics": sum(len(c["independent_replay"]["metric_rows"]) for c in fixtures.values()),
            "metric_rows_with_mismatches": sum(bool(r["mismatches"]) for case in fixtures.values()
                                               for r in case["independent_replay"]["metric_rows"]),
            "resolved_worked_citations": sum(sum(r["resolved_citations_by_table"].values())
                                            for r in validation["by_case"].values()),
        },
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        handle.write("\n")
    print(f"Wrote {len(fixtures)} cutoff-aware worked fixtures to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
