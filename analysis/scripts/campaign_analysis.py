#!/usr/bin/env python3
"""Audit campaign briefs, request obligations, and contrast cases in the released data."""

import difflib
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from business_metrics import READ_SCOPES, meets
from data_relationships import COMPARISON, LIMIT_VERSIONS, PEER_REPORTS, PEERS, SAFE, VIDEO, audit_query, bootstrap

ROOT = Path(__file__).resolve().parents[2]
OUTPUTS = ROOT / "analysis/outputs"
PHASES = ("dataset_inventory", "database_schema", "data_quality", "data_relationships",
          "business_metrics", "creative_analysis", "worked_examples")

# These review cues are independent and deliberately include contextual evidence as well as tasks.
# They are an inventory aid. The full request, brief and source records remain authoritative.
TEXT_CUES = {
    "historical_reference_review": r"past campaign report|reference extract|\bdelivery_\d+\b",
    "peer_benchmark_requested": r"engagement target for the next creative test|\bpeer\b",
    "funnel_reconciliation_requested": r"why .* and the final result disagree|performance deck credits|\bfunnel\b|still counts on the dashboard",
    "existing_comparison_review_requested": r"what can we claim|review the a/b report|completed (?:a/b |test|comparison)|both (?:completed |historical )?arms|assignment audit|justify.*translation|credit to the translation|what did the historical test isolate|reconstruct the .*experiment",
    "test_design_requested": r"(?:propos\w*|recommend\w*|design|draft|sketch|plan|outline|give|specify|try|test).*?(?:test|comparison|experiment|\ba/b\b|what to test next)|what would you test|where could we repeat|experiment if",
    "draft_test_awaits_approval": r"test is awaiting approval",
    "shared_spend_cap": r"shared cap covers",
    "fixed_routing_audit_bounds": r"fixed \d+-checkout cohort.*unresolved",
    "creative_approval_requested": r"placement approval requires|exactly should we keep visible|current handoff|signed storefront artwork clearance|what can go live|what must be displayed|inventory-approved|creative clearance|no alternate artwork|production rule",
    "copy_or_language_review": r"caption|opening.line|copy|headline|translation|tamil|telugu|spanish|(?:audience|caption) language",
    "timed_or_visual_review": r"timestamp|what exactly should we keep visible|what must be displayed|top 76%|no alternate artwork|opening.shot|exact artwork|product crop|playback|what can go live|watch|actual shoe still|actual video|served window|on.screen|without sound|image detail|video frames|windows shown",
    "new_asset_brief": r"brief for one new|brief for a new|design a new|commission a new",
}

SCOPE_DIMENSIONS = ("country", "region", "audience", "platform", "channel", "device", "os",
                    "language", "age_band")
TIMELINE_KEYS = ("as_of", "decision_deadline", "budget_usd", "secondary_metric", "secondary_operator",
                 "secondary_limit_pct", "outcome_value_usd", "incentive_cost_usd")
PAIR_COLUMNS = {
    "scope_and_cap": (*SCOPE_DIMENSIONS, "eligible", "max_spend_usd"),
    "delivery_and_spend": (*SCOPE_DIMENSIONS, "ad_id", "delivery_date", "spend_cents"),
    "primary_and_definition": (*SCOPE_DIMENSIONS, "ad_id", "delivery_date", "outcomes",
                               "outcome_reported_on", "outcome_settles_on", "measurement_definition"),
    "secondary_and_window": (*SCOPE_DIMENSIONS, "ad_id", "delivery_date", "numerator",
                             "denominator", "window_days", "secondary_reported_on", "secondary_settles_on"),
    "limit_version_and_reason": (*SCOPE_DIMENSIONS, "ad_id", "max_spend_usd", "remaining_capacity",
                                 "reported_on", "effective_on", "reason"),
    "comparison_design": (*SCOPE_DIMENSIONS, "ad_id", "assignment_method", "changed_element",
                          "held_fixed", "reported_on"),
    "playback_window": ("ad_id", "reported_on", "segment_start_ms", "segment_end_ms",
                        "playbacks_at_start", "playbacks_at_end", "cta_clicks"),
    "peer_reference": ("ad_id", "delivery_date"),
}
CAPABILITIES = {
    "01_case_evidence_packet": ("Deterministic SQL plus semantic review when a note changes interpretation",
        "Read the brief and request, resolve case-owned inventory, select cutoff-visible label-matched snapshots, and retain measurement windows, definitions and source IDs."),
    "02_metric_and_guardrail_arithmetic": ("Deterministic once the qualifying unit and denominator are resolved",
        "Reconcile funnel stages, measured zero, pending and undefined rates, pool compatible counts, check exact inequalities, and compute requested thresholds or interval bounds."),
    "03_eligibility_and_budget_constraints": ("Deterministic validation with semantic interpretation of terms",
        "Enforce scope and ad eligibility, date-effective caps, shared resource/capacity units, remaining budget, and evidence floors. Preserve withheld balance."),
    "04_special_booking_and_economics": ("Semantic extraction followed by deterministic calculation and feasibility checks",
        "Handle signed exclusive blocks, overlaps and bundles, whole-unit projections, scoped versus aggregate guardrails, and dated contribution or incentive terms."),
    "05_comparison_and_benchmark": ("Semantic reasoning with deterministic arm arithmetic and optional media inspection",
        "Use both arms and test actual treatment, assignment, scope and deduplication. Assess historical references and peers for comparability before drawing conclusions."),
    "06_creative_clearance_and_treatment": ("Semantic text reasoning and targeted multimodal interpretation",
        "Match the exact shipped asset, language, offer and CTA or original-video interval to the signed clearance. Keep asset hashes separate from ad and measurement identity."),
    "07_followup_experiment": ("Semantic design with deterministic test cost, cohort and timing checks",
        "Propose an isolated change and switch criterion. Price arms and fees against the residual after rollout and confirm unique enrollment plus delivery and reporting time when cited."),
    "08_traceable_case_record": ("Deterministic schema and citation validation with semantic synthesis",
        "Reconcile money, preserve metric states, attach source IDs to material claims, and check that each requested answer or conditional output is present."),
}
BUSINESS_RISKS = (
    "Separate audience from city and check dresser-model or safety artwork clearance.",
    "Count retained featured units rather than orders or gross checkouts. Resolve per-SKU economics and inventory clearance.",
    "Keep attributed install and fulfilled order windows together. Distinguish pooled rollout rates from local caps and verify the exact pickup excerpt.",
    "Poster interaction precedes a confirmed claim. Verify participating poster geography, visual or silent approval, and promotion close.",
    "Verify successful delivery of the intended edition and its destination. Clear the general versus financial-services placement and time any copy test.",
    "Use one household with four distinct active lines and required completed ports. Confirm the cleared price treatment or served window.",
    "Validate model fit, retained order and serviceable pin code. Missing catalog copy can coexist with valid creative and signed offer terms.",
    "A supported-device estimate must be completed. Check approved render and distinguish shown finish from general product naming.",
    "Exclude existing-brand households and late reversals when specified. Check household overlap, selection and the actually served feature window.",
    "Use first confirmed guide delivery in the intended edition and cohort. A form or inferred download cannot replace the confirmed PDF.",
    "Count retained eligible playset orders and preserve order-unit contribution, date and offer treatment.",
    "Count attended demos for qualifying companies. A target-company share floor differs from a no-show ceiling.",
    "Credit one workspace only after both assigned channels publish. Text-only can be the shipped treatment and old extracts can be ineligible.",
    "Stop at first eligible open in the designated exercise area. Inspect the exact approved first-session messaging.",
    "Require a fulfilled featured multipack and stock available in the approved service area. Account for holiday timing.",
    "Use receipt and valid code together. Exact storefront address and signed crop permission can block an otherwise clearing ad.",
    "Require attended E-Tech drive in the correct trim and a participating dealer. Check calendar slot, audience and offer consistency.",
    "Use first fulfilled grocery order from eligible shoppers and ZIPs. Read first-order credit and the served basket or household treatment.",
    "Use paid delivered app orders. Check caption language, scope locale and offer or PIN-code eligibility separately.",
    "Use retained featured Air Monarch orders. Check signed SKU finish, explicit offer terms, stock or scope cap, and eligible cohort.",
    "Installs are an intermediate event for the first fulfilled order. Check early-access drop timing and uninstall window.",
    "One fulfilled eligible pickup per order ID. Verify flavor and stock; a larger crop can change more than composition.",
    "Use the assigned test-mode checkout; live routing is a separate guardrail. Honor an explicitly fixed audit denominator and uncertainty bounds.",
    "Verify the published URL and workflow. Check approved awareness versus proof-of-results window; visual assets can lack catalog copy.",
    "Use the retained featured SKU. Inspect the actual running versus close-up clip and account for shared market limits.",
    "Verify retained Coastal Collection stock and dated net contributions. Do not substitute absolute sales or list price.",
    "Use retained baskets with the featured bar after substitutions. Read the signed flavor/context placement and contribution terms.",
    "Use eligible organizations that actually reached sandbox publication. Check Texas/New York audience assignment and signed booking caps.",
    "Count submitted reviews of passing starter-repo changes. Separate a verified test result from interview footage, draft tests, and shared rollout cap.",
    "Require verified assigned-workflow output after new installation in the correct practice organization. Separate rollout caps from follow-up test feasibility.",
)


def index(rows, key="case_id"):
    groups = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return groups


def ordered(values):
    return sorted(values, key=lambda v: int(v.removeprefix("case_")))


def load_prior():
    priors, fingerprints = {}, {}
    for name in PHASES:
        source = OUTPUTS / f"{name}.json"
        raw = source.read_bytes()
        priors[name] = json.loads(raw)
        fingerprints[source.relative_to(ROOT).as_posix()] = hashlib.sha256(raw).hexdigest()
    for report in sorted((ROOT / "analysis/reports").glob("0[0-7]_*.md")):
        fingerprints[report.relative_to(ROOT).as_posix()] = hashlib.sha256(report.read_bytes()).hexdigest()
    return priors, fingerprints


def count_by(cases, field):
    return {subset: dict(sorted(Counter(p[field] for p in cases if p["subset"] == subset).items()))
            for subset in ("scored", "sample")}


def read_sources():
    queries = {}
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        requests, briefs, facts = bootstrap(db)
        # Include both eligible and rejected case scopes to keep the exclusion evidence.
        sources = {name: index(audit_query(db, queries, name, sql)) for name, sql in (
            ("scopes", READ_SCOPES), ("selected_deliveries", SAFE), ("visible_limits", LIMIT_VERSIONS),
            ("comparison_memberships", COMPARISON), ("video_segments", VIDEO),
            ("peer_deliveries", PEERS), ("peer_reports", PEER_REPORTS),
        )}
    return requests, briefs, facts, sources, queries


def explicit_terms(request, cutoff):
    """Extract source-stated quantities without picking an allocation."""
    question = request["question"]
    result = {}
    shared = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", question, re.I)
    if shared:
        versions = [{"date": d, "amount_usd": amount, "visible_and_effective_at_cutoff": d <= cutoff}
                    for d, amount in re.findall(
                        r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$([\d.]+)\b",
                        question, re.I)]
        result["shared_spend_cap"] = {"ad_ids": list(shared.groups()), "versions_from_question": versions}
    audit = re.search(r"fixed (\d+)-checkout cohort: (\d+) have been adjudicated and (\w+) are unresolved.*?"
                      r"each unresolved checkout can add at most one misroute.*?records (\d+) misroutes?",
                      question, re.I)
    if audit and request["secondary_operator"] == "<=":
        total, known, _, affected = audit.groups()
        total, known, affected = int(total), int(known), int(affected)
        missing = total - known
        assert 0 <= affected <= known <= total and total > 0
        limit = Decimal(request["secondary_limit_pct"])
        max_events = int((limit * total / 100).to_integral_value(rounding=ROUND_FLOOR))
        result["fixed_denominator_routing_audit"] = {
            "total": total, "adjudicated": known, "unresolved": missing, "observed_misroutes": affected,
            "best_pct": str(Decimal(100 * affected) / total),
            "worst_pct": str(Decimal(100 * (affected + missing)) / total),
            "additional_events_allowed_at_limit": max_events - affected,
            "worst_case_meets_limit": affected + missing <= max_events,
        }
    return result


def make_cases(requests, facts, sources, priors):
    business = priors["business_metrics"]
    quality = priors["data_quality"]
    creative = priors["creative_analysis"]
    relationships = priors["data_relationships"]
    worked = priors["worked_examples"]
    assert set(requests) == set(business["cases"]) == set(quality["cases"]) == set(creative["cases"]) == set(relationships["coverage"])
    assert set(worked["fixtures"]) == {case for case, fact in facts.items() if fact["subset"] == "sample"}
    by_case = {}
    for case in ordered(requests):
        request = requests[case]
        question = request["question"]
        metrics = business["cases"][case]
        scope_rows = sources["scopes"][case]
        limits = sources["visible_limits"][case]
        comparison = sources["comparison_memberships"][case]
        video = sources["video_segments"][case]
        cr = creative["cases"][case]
        selected = sources["selected_deliveries"][case]
        q = quality["cases"][case]
        assert metrics["question"] == cr["question"] == question and q["as_of"] == request["as_of"]
        assert metrics["subset"] == facts[case]["subset"]
        assert {r["delivery_id"]: [r["outcome_id"], r["secondary_id"]] for r in selected} == relationships["coverage"][case]["visible_delivery_evidence"]
        assert {r["comparison_id"] for r in comparison} == set(cr["observed_comparison_ids"])
        assert {r["segment_report_id"] for r in video} == set(cr["visible_segment_report_ids"])
        assert all(r["reported_on"] <= request["as_of"] for r in limits + comparison + video)
        for r in selected:
            assert r["delivery_date"] <= request["as_of"]
            assert all(r[k] is None or r[k] <= request["as_of"] for k in ("outcome_reported_on", "secondary_reported_on"))
        cues = sorted(name for name, pattern in TEXT_CUES.items() if re.search(pattern, question, re.I | re.S))
        stress = set(cues) | set(metrics["flags"])
        eligible = [r for r in selected if r["eligible"] == 1]
        special = metrics["allocation_requirement"] in {
            "fixed_options_and_bundle", "full_budget_exclusive_finance", "one_indivisible_signed_block",
            "one_block_with_dated_unit_terms",
        }
        def eligible_status(row):
            return {"guardrail_pass": meets(row["numerator"], row["denominator"],
                                            request["secondary_operator"], Decimal(request["secondary_limit_pct"])),
                    "pending_primary": row["outcome_id"] is not None and row["outcomes"] is None,
                    "pending_secondary": row["secondary_id"] is not None and row["numerator"] is None}

        comparison_ids = sorted({r["comparison_id"] for r in comparison})
        cutoff_sensitive = any(q["future_records"]["direct"].values())
        proposed = bool(stress & {"test_design_requested", "draft_test_awaits_approval"}) or metrics["allocation_requirement"] == "rollout_then_priced_test"
        layer = {
            "data_revision_or_effectivity": cutoff_sensitive,
            "pending_or_measured_zero": any(r["outcomes"] in (None, 0) or r["numerator"] is None for r in eligible),
            "shared_or_conditional_gate": bool(stress & {"shared_spend_cap", "minimum_confirmed_outcomes",
                                                         "fixed_routing_audit_bounds", "funded_market_secondary"}),
            "nonstandard_economics_or_booking": special or request["objective"] == "net_value",
            "comparison_or_benchmark": bool(comparison_ids or stress & {"historical_reference_review",
                                                                         "peer_benchmark_requested", "existing_comparison_review_requested"}),
            "creative_treatment": bool(cr["focused_interpretation"] or stress & {"creative_approval_requested",
                                                                                "timed_or_visual_review", "copy_or_language_review",
                                                                                "new_asset_brief"}),
            "followup_experiment": proposed,
        }
        # Route counts measure review exposure. Presence alone is not an instruction to inspect media.
        has_media = any(r["media"] for r in cr["visible_delivery_candidates"])
        multimodal = has_media and (bool(cr["focused_interpretation"]) or "timed_or_visual_review" in stress
                                   or ("creative_approval_requested" in stress and bool(video)))
        semantic = "funnel_reconciliation_requested" in stress or any(layer[k] for k in (
            "shared_or_conditional_gate", "nonstandard_economics_or_booking", "comparison_or_benchmark",
            "creative_treatment", "followup_experiment"))
        routing = "deterministic_plus_semantic_and_multimodal_review" if multimodal else (
            "deterministic_plus_semantic_review" if semantic else "deterministic_core")
        by_case[case] = {
            **request, "subset": facts[case]["subset"],
            "brief_path": quality["briefs"][request["campaign_id"]]["path"],
            "allocation_group": metrics["allocation_requirement"],
            "request_cues": cues, "phase05_flags": metrics["flags"],
            "minimum_confirmed_outcomes_for_unproven_option": metrics["minimum_confirmed_outcomes_for_unproven_option"],
            "numeric_terms_from_request": explicit_terms(request, request["as_of"]),
            "dates": {"decision_days_after_cutoff": (date.fromisoformat(request["decision_deadline"])
                                                    - date.fromisoformat(request["as_of"])).days},
            "scope_evidence": scope_rows, "selected_delivery_evidence": selected,
            "eligible_delivery_diagnostics": {r["delivery_id"]: eligible_status(r) for r in eligible},
            "published_limit_versions": limits,
            "as_of_applicable_limit_candidate_ids": sorted(r["limit_id"] for r in cr["applicable_on_cutoff_limit_candidates"]),
            "future_effective_published_limit_ids": sorted(r["limit_id"] for r in limits if r["effective_on"] > request["as_of"]),
            "comparison_evidence": comparison,
            "segment_report_ids": sorted(r["segment_report_id"] for r in video),
            "media_by_ad_from_phase06": {r["ad_id"]: r["media"] for r in cr["visible_delivery_candidates"]},
            "peer_delivery_ids": sorted(r["delivery_id"] for r in sources["peer_deliveries"][case]),
            "peer_report_ids": sorted(r["report_id"] for r in sources["peer_reports"][case]),
            "literal_request_ids": cr["literal_request_ids"],
            "literal_ids_outside_phase06_selected_route": cr["literal_ids_outside_selected_evidence"],
            "creative_notes_from_phase06": cr["focused_interpretation"],
            "future_evidence_excluded_by_route": q["future_records"],
            "complexity_dimensions": [key for key, value in layer.items() if value],
            "route_estimate": routing,
        }
    return by_case


def analysis_pattern(p):
    labels = set(p["request_cues"])
    allocation = p["allocation_group"]
    if allocation in {"fixed_options_and_bundle", "full_budget_exclusive_finance",
                      "one_indivisible_signed_block", "one_block_with_dated_unit_terms", "rollout_then_priced_test"}:
        return allocation
    if "fixed_routing_audit_bounds" in labels:
        return "worst_case_authorization"
    if "shared_spend_cap" in labels:
        return "shared_cap_and_draft_test"
    if "creative_approval_requested" in labels:
        return "creative_placement_gate"
    if "peer_benchmark_requested" in labels or "historical_reference_review" in labels:
        return "benchmark_comparability"
    if "existing_comparison_review_requested" in labels or p["comparison_evidence"]:
        return "observed_comparison_and_rollout"
    if p["minimum_confirmed_outcomes_for_unproven_option"] is not None:
        return "minimum_confirmed_evidence"
    if "funnel_reconciliation_requested" in labels:
        return "funnel_or_deck_reconciliation"
    if "test_design_requested" in labels or "draft_test_awaits_approval" in labels:
        return "rollout_and_unpriced_test"
    if allocation in {"explicit_multiple_markets_or_split", "zero_rollout_budget"}:
        return allocation
    return "scoped_rollout_and_guardrail"


def members(cases, predicate):
    return {f"{subset}_case_ids": [case for case, p in cases.items() if p["subset"] == subset and predicate(p)]
            for subset in ("scored", "sample")}


def coverage(cases, prior):
    by_capability = {
        "01_case_evidence_packet": lambda p: True,
        "02_metric_and_guardrail_arithmetic": lambda p: True,
        "03_eligibility_and_budget_constraints": lambda p: True,
        "04_special_booking_and_economics": lambda p: "nonstandard_economics_or_booking" in p["complexity_dimensions"],
        "05_comparison_and_benchmark": lambda p: "comparison_or_benchmark" in p["complexity_dimensions"],
        "06_creative_clearance_and_treatment": lambda p: "creative_treatment" in p["complexity_dimensions"],
        "07_followup_experiment": lambda p: "followup_experiment" in p["complexity_dimensions"],
        "08_traceable_case_record": lambda p: True,
    }
    capabilities = {key: {"responsibility": role, "scope": task, **members(cases, by_capability[key])}
                    for key, (role, task) in CAPABILITIES.items()}
    for v in capabilities.values():
        v["scored_coverage_pct"] = str(Decimal(len(v["scored_case_ids"])) / Decimal(5))
    patterns = {key: members(cases, lambda p: p["decision_pattern"] == key)
                for key in sorted({p["decision_pattern"] for p in cases.values()})}
    cues = {key: members(cases, lambda p: key in p["request_cues"]) for key in TEXT_CUES}
    dimensions = {key: members(cases, lambda p: key in p["complexity_dimensions"])
                  for key in sorted({k for p in cases.values() for k in p["complexity_dimensions"]})}
    strata = {"all_scored_with_no_worked_example_for_pattern": [case for pattern in patterns.values()
              if not pattern["sample_case_ids"] for case in pattern["scored_case_ids"]],
              "phase07_unrepresented_scenarios": {
                  axis: {key: counts for key, counts in values.items()
                         if counts["scored_case_ids"] and not counts["sample_case_ids"]}
                  for axis, values in prior["scenario_coverage"].items()},
              "overlapping_dimensions": dimensions, "request_cues": cues, "patterns": patterns,
              "capabilities": capabilities}
    return strata


def brief_profiles(cases, briefs):
    by_campaign = index(cases.values(), "campaign_id")
    profiles = {}
    for campaign, brief in sorted(briefs.items()):
        path = ROOT / "dataset/campaign_briefs" / brief["path"]
        text = path.read_text(encoding="utf-8")
        context = text.split("## What the campaign is about", 1)[1].split("## Success criteria", 1)[0].strip()
        rows = by_campaign[campaign]
        brief_fields = brief["fields"]
        profiles[campaign] = {
            "title": text.splitlines()[0].removeprefix("# "),
            "brief": path.relative_to(ROOT).as_posix(),
            "documented_context_and_eligibility": context,
            "documented_primary_metric": brief_fields["Primary metric"],
            "documented_qualifying_outcome": brief_fields["Qualifying outcome"],
            "documented_total_budget_usd": brief["parsed_total_budget_usd"],
            "documented_testing_allowance_usd": brief["parsed_testing_allowance_usd"],
            "documented_deadline_and_timing": brief_fields["Decision deadline"],
            "observed_requests": {subset: [p["case_id"] for p in rows if p["subset"] == subset]
                                  for subset in ("scored", "sample")},
            "observed_objectives": count_by(rows, "objective"),
            "observed_qualifying_event_and_secondary_contracts": [
                {"event": event, "metric": metric, "operator": operator,
                 "request_thresholds_pct": sorted({format(Decimal(p["secondary_limit_pct"]).normalize(), "f")
                                                   for p in bucket}, key=Decimal),
                 "scored_ids": [p["case_id"] for p in bucket if p["subset"] == "scored"],
                 "sample_ids": [p["case_id"] for p in bucket if p["subset"] == "sample"]}
                for (event, metric, operator), bucket in sorted(group_contracts(rows).items())],
            "request_budget_range_usd": [str(extreme(Decimal(p["budget_usd"]) for p in rows)) for extreme in (min, max)],
            "observed_eligible_regions": sorted({s["region"] for p in rows for s in p["scope_evidence"]
                                                  if s["eligible"] == 1 and s["region"]}),
            "observed_request_patterns": count_by(rows, "decision_pattern"),
            "request_specific_reviews": {label: [p["case_id"] for p in rows if label in p["request_cues"]]
                                         for label in TEXT_CUES if any(label in p["request_cues"] for p in rows)},
            "implementation_risk_note": BUSINESS_RISKS[int(campaign.split("_")[1]) - 1],
        }
    return profiles


def group_contracts(rows):
    groups = defaultdict(list)
    for p in rows:
        groups[p["success_event"], p["secondary_metric"], p["secondary_operator"]].append(p)
    return groups


def normalized_opening(text):
    return re.sub(r"\d+", "#", text.split(". ", 1)[0].split("?", 1)[0].casefold())


def pair_text_changes(a, b):
    left, right = a.split(), b.split()
    for op, i, j, k, l in difflib.SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
        if op != "equal":
            yield {"op": op, "left": " ".join(left[i:j]), "right": " ".join(right[k:l])}


def pair_rows(case, sources):
    scope = {r["scope_id"]: r for r in sources["scopes"][case]}
    delivery = {r["delivery_id"]: r for r in sources["selected_deliveries"][case]}
    scoped_delivery = [{**scope[r["scope_id"]], **r} for r in delivery.values()]
    return {
        "scope_and_cap": scope.values(),
        "delivery_and_spend": scoped_delivery, "primary_and_definition": scoped_delivery,
        "secondary_and_window": scoped_delivery,
        "limit_version_and_reason": [{**scope[r["scope_id"]], **r} for r in sources["visible_limits"][case]],
        "comparison_design": [{**scope[r["scope_id"]], **r} for r in sources["comparison_memberships"][case]],
        "playback_window": [{**delivery[r["delivery_id"]], **r} for r in sources["video_segments"][case]],
        "peer_reference": sources["peer_deliveries"][case],
    }


def compare_pair(a, b, sources, method):
    left, right = pair_rows(a["case_id"], sources), pair_rows(b["case_id"], sources)
    deltas = {}
    for kind, columns in PAIR_COLUMNS.items():
        def tally(rows):
            return Counter(tuple(r[k] for k in columns) for r in rows)
        l_count, r_count = tally(left[kind]), tally(right[kind])
        if l_count != r_count:
            deltas[kind] = {
                side: [{**dict(zip(columns, entry)), "multiplicity": delta[entry]}
                       for entry in sorted(delta, key=repr)]
                for side, delta in (("left_only", l_count - r_count), ("right_only", r_count - l_count))}
    fields = {k: [a[k], b[k]] for k in TIMELINE_KEYS if a[k] != b[k]}
    return {"case_ids": [a["case_id"], b["case_id"]], "campaign_id": a["campaign_id"],
            "method": method, "same_question_text": a["question"] == b["question"],
            "structured_changes": fields,
            "question_word_changes": list(pair_text_changes(a["question"], b["question"])),
            "evidence_delta": deltas}


def pairing(cases, sources):
    openings = defaultdict(list)
    exact_contracts = defaultdict(list)
    for p in cases.values():
        openings[p["subset"], p["campaign_id"], normalized_opening(p["question"])].append(p)
        if p["subset"] == "sample" and p["allocation_group"] == "rollout_then_priced_test":
            exact_contracts[p["campaign_id"], *(p[k] for k in TIMELINE_KEYS)].append(p)
    scored_pairs, sample_pairs = [], []
    for (subset, _, _), group in openings.items():
        if len(group) == 2:
            pair = compare_pair(*group, sources, "same_subset_campaign_and_normalized_opening")
            (scored_pairs if subset == "scored" else sample_pairs).append(pair)
    seen = {tuple(pair["case_ids"]) for pair in sample_pairs}
    for group in exact_contracts.values():
        if len(group) == 2 and tuple(p["case_id"] for p in group) not in seen:
            sample_pairs.append(compare_pair(*group, sources, "same_sample_campaign_and_priced_test_contract"))
    # Adjacent structured cutoffs are useful to compare, but these are separate cases, not counterfactuals.
    matched_questions = defaultdict(list)
    for p in cases.values():
        matched_questions[p["campaign_id"], p["success_event"], p["secondary_metric"], p["secondary_operator"]].append(p)
    closest_by_axis = {"as_of": [], "budget_usd": []}
    for group in matched_questions.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if all(a[k] == b[k] for k in closest_by_axis):
                    continue
                similarity = difflib.SequenceMatcher(None, a["question"].casefold().split(),
                                                     b["question"].casefold().split(), autojunk=False).ratio()
                if similarity < 0.65:
                    continue
                for field, links in closest_by_axis.items():
                    if a[field] != b[field]:
                        links.append((similarity, a["case_id"], b["case_id"]))
    supplementary = {axis: [
        {**compare_pair(cases[a], cases[b], sources, "same_event_and_guardrail_with_similar_text"),
         "question_token_similarity": round(score, 4)}
        for score, a, b in sorted(links, key=lambda item: (-item[0], item[1], item[2]))[:12]]
        for axis, links in closest_by_axis.items()}
    return {
        "scored": scored_pairs, "sample": sample_pairs, "cutoff_and_budget_exploratory": supplementary,
        "summary": {"scored_pairs": len(scored_pairs), "sample_pairs": len(sample_pairs),
                    "exact_question_scored_pairs": sum(p["same_question_text"] for p in scored_pairs),
                    "scored_pairs_with_structured_delta": sum(bool(p["structured_changes"]) for p in scored_pairs),
                    "scored_pairs_by_evidence_delta": dict(sorted(Counter(k for p in scored_pairs
                                                                          for k in p["evidence_delta"]).items()))},
    }


def main():
    priors, fingerprints = load_prior()
    requests, briefs, facts, sources, sql = read_sources()
    assert briefs == priors["data_quality"]["briefs"]
    cases = make_cases(requests, facts, sources, priors)
    assert len(briefs) == 30 and len(cases) == 537
    for p in cases.values():
        p["decision_pattern"] = analysis_pattern(p)
        p["complexity_dimension_count"] = len(p["complexity_dimensions"])
        p["complexity_band"] = ("0 baseline", "1–2 added dimensions", "3+ added dimensions")[
            sum(p["complexity_dimension_count"] >= threshold for threshold in (1, 3))]
    output = {
        "analysis_version": 1, "classification_status": {
            "brief_and_request": "Documented release text",
            "source_evidence": "Cutoff-visible observations; metric and limit interpretation may need review",
            "decision_pattern_and_complexity": "Auditable analyst screens, not evaluator categories",
            "capabilities": "Proposed implementation responsibilities and review exposure, not accuracy"},
        "campaigns": brief_profiles(cases, briefs), "cases": cases,
        "scenario_coverage": coverage(cases, priors["worked_examples"]),
        "pairs": pairing(cases, sources),
        "distribution": {**{field: count_by(cases.values(), field) for field in
                            ("objective", "secondary_operator", "allocation_group", "decision_pattern",
                             "complexity_band", "route_estimate")},
                         "complexity_dimension_count": count_by(cases.values(), "complexity_dimension_count")},
        "text_screen_regexes": TEXT_CUES, "sql_execution": sql, "reviewed_artifact_sha256": fingerprints,
        "method_limits": [
            "Pattern counts use a priority-ordered screen; overlapping capabilities and cues retain case IDs.",
            "Scope eligibility and caps in this audit are source values. Signed placement or other case-specific gates may further narrow eligibility.",
            "An applicable limit version candidate is not a universal instruction to book at its cap. Interpret the authorized horizon and any pooled or capacity terms.",
            "Pair matching strips case-local source identifiers from evidence content comparisons; source IDs remain in each case. Same wording or apparent numeric difference does not prove an isolated change.",
            "The comparative cutoff/budget list samples high text similarity within a shared event and guardrail, and does not imply a controlled pair.",
            "Routes estimate investigation work; all cases still need semantic contract validation and a cited explanation.",
        ],
    }
    (OUTPUTS / "campaign_analysis.json").write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
