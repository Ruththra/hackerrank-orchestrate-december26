"""Development-only paired contrasts, optional recovery, and bounded results."""

from collections import Counter
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
import json
import unittest
from unittest.mock import patch

from agent.evidence import Dataset, EvidenceError, EvidenceErrorCode, open_evidence
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.tools import ErrorCode, EvidenceTools, ToolName
from agent.trace import verify_replay
from test_relational import RELEASE, source_rows


class StageTwoAcceptance(unittest.TestCase):
    def test_production_pair_contrasts_and_separate_unpaired_routes(self):
        fixture = RELEASE.parent / "analysis/outputs/edge_cases.json"
        paired = json.loads(fixture.read_text(), parse_float=Decimal)["paired_case_regressions"]
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset)
        raw_deliveries = {r["delivery_id"]: r for r in source_rows("delivery_report")}
        raw_scopes = {r["scope_id"]: r for r in source_rows("case_scopes")}
        covered = set()
        route_checks = Counter()
        with open_evidence(dataset) as reader:
            run = EvidenceTools(dataset, reader, registry)
            for group in paired["groups"]:
                before, after = group["case_ids"]
                self.assertNotIn(before, covered)
                self.assertNotIn(after, covered)
                covered.update((before, after))
                for case_id in (before, after):
                    case = registry.case(case_id)
                    expected = group["evidence"][case_id]
                    self.assertEqual(case.request.campaign_id, group["campaign_id"])
                    self.assertEqual(case.request.as_of.isoformat(), expected["as_of"])
                    self.assertEqual(case.request.decision_deadline.isoformat(), expected["decision_deadline"])
                    self.assertEqual(case.budget_usd, Decimal(expected["budget_usd"]))
                    session = run.bind(case, authorized_rollout_on=case.request.as_of)
                    snapshots = self.items(session, ToolName.SNAPSHOTS)
                    constraints = session.call(ToolName.CONSTRAINTS, {"rollout_on": expected["as_of"]})
                    self.assertIsNone(constraints.error)
                    scopes = {s.scope_id: s for s in constraints.data.metadata["scopes"]}
                    self.assertEqual(set(scopes), {r["scope_id"] for r in expected["scope_records"]})
                    for scope in expected["scope_records"]:
                        actual = scopes[scope["scope_id"]]
                        self.assertEqual((actual.region, actual.eligible, actual.max_spend_usd),
                                         (scope["region"], bool(scope["eligible"]), scope["max_spend_usd"]))
                    observed = {s.delivery.delivery_id: s for s in snapshots}
                    self.assertEqual(set(observed), {r["delivery_id"] for r in expected["delivery_records"]})
                    observed_ids = set(observed)
                    validations = {(p.scope_id, p.ad_id): p.validation for p in self.items(session, ToolName.GUARDRAILS)}
                    for row in expected["delivery_records"]:
                        snap = observed[row["delivery_id"]]
                        d = snap.delivery
                        self.assertEqual((d.scope_id, d.ad_id, d.spend_usd * 100),
                                         (row["scope_id"], row["ad_id"], row["spend_cents"]))
                        outcome, secondary = snap.outcome.selected, snap.secondary.selected
                        self.assertEqual(outcome.report_id if outcome else None, row["outcome_id"])
                        self.assertEqual(outcome.count if outcome else None, row["outcomes"])
                        self.assertEqual(secondary.report_id if secondary else None, row["secondary_id"])
                        self.assertEqual(secondary.numerator if secondary else None, row["numerator"])
                        self.assertEqual(secondary.denominator if secondary else None, row["denominator"])
                        observed_ids.update(r.report_id for r in (outcome, secondary) if r)
                        verdict = validations[d.scope_id, d.ad_id].secondary
                        if row["source_eligible"] and len(verdict.metric.coverage.all_delivery_ids) == 1:
                            self.assertIs(verdict.meets_limit, row["secondary_point_estimate_verdict"])
                    published = {v.source.source_id: v
                                 for p in constraints.data.items for v in p.ad_limit.versions}
                    self.assertEqual(set(published), {v["limit_id"] for v in expected["limit_records"]})
                    selected_limits = {p.ad_limit.selected.source.source_id
                                       for p in constraints.data.items if p.ad_limit.selected}
                    for row in expected["limit_records"]:
                        version = published[row["limit_id"]]
                        self.assertEqual((version.reported_on.isoformat(), version.effective_on.isoformat(),
                                          version.max_spend_usd, version.capacity.remaining if version.capacity else None),
                                         (row["reported_on"], row["effective_on"], row["max_spend_usd"],
                                          row["remaining_capacity"]))
                        self.assertEqual(version.timing.state.value == "applicable",
                                         row["effective_on"] <= expected["as_of"])
                        self.assertEqual(row["limit_id"] in selected_limits, row["as_of_candidate"])
                    observed_ids.update(selected_limits)
                    comparisons = {c.comparison_id for c in self.items(session, ToolName.COMPARISONS)}
                    segments = {s.report_id for s in self.items(session, ToolName.SEGMENTS)}
                    self.assertEqual(comparisons, set(expected["comparison_ids"]))
                    self.assertEqual(segments, set(expected["segment_ids"]))
                    observed_ids.update(comparisons | segments)
                    for excluded in expected["exclude_after_cutoff"].values():
                        self.assertFalse(observed_ids.intersection(excluded))
                route_checks.update(group["applicable_regression_checks"].keys())
            unpaired = set(paired["unpaired_scored_ids"])
            self.assertFalse(unpaired & covered)
            self.assertEqual(unpaired | covered, {case.request.case_id for case in registry})
            for case_id in sorted(unpaired):
                case = registry.case(case_id)
                session = run.bind(case)
                data = self.items(session, ToolName.OWNED)
                expected = {key: row for key, row in raw_deliveries.items()
                            if raw_scopes[row["scope_id"]]["case_id"] == case_id
                            and row["delivery_date"] <= case.request.as_of.isoformat()}
                self.assertEqual({x.delivery.delivery_id for x in data}, expected.keys())
                guards = self.items(session, ToolName.GUARDRAILS)
                reports = {s.secondary.selected.report_id: s.secondary.selected
                           for s in self.items(session, ToolName.SNAPSHOTS) if s.secondary.selected}
                for p in guards:
                    g = p.validation.secondary
                    if g.meets_limit is not None:
                        value = g.metric.coverage
                        self.assertEqual(len(value.selected_report_ids), 1)
                        raw = reports[value.selected_report_ids[0]]
                        ratio = Fraction(100 * raw.numerator, raw.denominator)
                        limit = Fraction(case.request.secondary_limit_pct)
                        self.assertIs(g.meets_limit, ratio <= limit if g.operator.value == "<=" else ratio >= limit)
        self.assertEqual((len(paired["groups"]), len(covered), len(unpaired)), (225, 450, 50))
        self.assertEqual(dict(route_checks), paired["check_frequency"])

    @staticmethod
    def items(session, tool):
        result = session.call(tool)
        items = []
        while True:
            if result.error is not None:
                raise AssertionError(result.error)
            items.extend(result.data.items)
            if result.page.next_offset is None:
                return items
            result = session.call(tool, {"offset": result.page.next_offset})

    def test_optional_clearance_query_failure_keeps_ad_and_performance(self):
        dataset = Dataset(RELEASE)
        cases = load_cases(dataset, mode=InputMode.SAMPLE)
        with open_evidence(dataset) as reader:
            run = EvidenceTools(dataset, reader, cases)
            session = run.bind(cases.case("case_01"))
            normal = session.call(ToolName.CREATIVE, {"ad_id": "ad_12"})
            other = run.bind(cases.case("case_01"))
            failure = EvidenceError(EvidenceErrorCode.QUERY_FAILED, "internal /absolute/db/path")
            with patch.object(run.constraints, "retrieve", side_effect=failure):
                self.assertEqual(other.call(ToolName.CONSTRAINTS).error.code, ErrorCode.SOURCE_ERROR)
                degraded = other.call(ToolName.CREATIVE, {"ad_id": "ad_12"})
                self.assertIsNone(degraded.error)
                self.assertEqual(degraded.data.clearance_issue, "query_failed")
                self.assertEqual(degraded.data.copy, normal.data.copy)
                self.assertEqual(degraded.data.assets, normal.data.assets)
                self.assertEqual(other.call(ToolName.METRICS).to_json(),
                                 session.call(ToolName.METRICS).to_json())
                self.assertNotIn("/absolute", other.traces[-2].to_json())
            self.assertEqual(other.call(ToolName.CREATIVE, {"ad_id": "ad_12"}).to_json(), normal.to_json())

    def test_oversize_response_records_only_structured_error(self):
        dataset = Dataset(RELEASE)
        cases = load_cases(dataset, mode=InputMode.SAMPLE)
        with open_evidence(dataset) as reader:
            run = EvidenceTools(dataset, reader, cases)
            session = run.bind(cases.case("case_01"))
            actual = session._handlers[ToolName.REQUEST]({})
            oversized = replace(actual, data=replace(actual.data, brief_text="x" * (256 * 1024)))
            with patch.dict(session._handlers, {ToolName.REQUEST: lambda _: oversized}):
                response = session.call(ToolName.REQUEST)
            self.assertEqual(response.error.code, ErrorCode.RESPONSE_TOO_LARGE)
            self.assertIsNone(response.data)
            self.assertEqual(response.sources, ())
            self.assertNotIn("x" * 32, run.traces[-1].to_json())
            self.assertIsNone(session.call(ToolName.REQUEST).error)

    def test_release_trace_sample_replays_dispatch_and_provenance(self):
        dataset = Dataset(RELEASE, "december-2026-release")
        for mode in InputMode:
            cases = load_cases(dataset, mode=mode)
            with open_evidence(dataset) as reader:
                run = EvidenceTools(dataset, reader, cases)
                for case in cases:
                    session = run.bind(case)
                    result = session.call(ToolName.SNAPSHOTS, {"limit": 1})
                    self.assertIsNone(result.error)
                lines = tuple(t.to_json() for t in run.traces)
            with open_evidence(dataset) as reader:
                self.assertEqual(verify_replay(lines, EvidenceTools(dataset, reader, cases)), len(cases))

    def test_one_item_pages_preserve_order_and_lineage(self):
        dataset = Dataset(RELEASE)
        cases = load_cases(dataset, mode=InputMode.SAMPLE)
        with open_evidence(dataset) as reader:
            session = EvidenceTools(dataset, reader, cases).bind(cases.case("case_01"))
            tool = ToolName.SNAPSHOTS
            unpaged = session.call(tool)
            offset = 0
            items, sources = [], set()
            while offset is not None:
                page = session.call(tool, {"limit": 1, "offset": offset})
                self.assertIsNone(page.error)
                self.assertEqual(len(page.data.items), 1)
                items.extend(page.data.items)
                sources.update(page.sources)
                offset = page.page.next_offset
            self.assertEqual(tuple(items), unpaged.data.items)
            self.assertEqual(sources, set(unpaged.sources))
            past_end = session.call(tool, {"limit": 1, "offset": len(items)})
            self.assertEqual(past_end.data.items, ())
            self.assertIsNone(past_end.page.next_offset)

    def test_canonical_json_preserves_numeric_tokens_and_ascii_escapes(self):
        value = {"z": [None, True, False, 17, Decimal("-0.00"), Decimal("1.230E+23")],
                 "é": "slot\n“B”"}
        self.assertEqual(exact_json(value), r'{"z":[null,true,false,17,-0.00,1.230E+23],"\u00e9":"slot\n\u201cB\u201d"}')
