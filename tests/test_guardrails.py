"""Independent guardrail reconciliation and exact boundary witnesses."""

from collections import Counter
import csv
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
import json
import re
import unittest

from agent.decision import ExcludedEvidence, MetricState, PoolingEvidence, Ratio, calculate_case, calculate_cohort
from agent.evidence import Dataset, open_evidence
from agent.guardrails import (
    GuardrailBasis, MetricStatus, Verdict, evaluate_guardrail, evaluate_projected, metric_json,
    metric_status, minimum_outcomes, validate_case,
)
from agent.relational import RelationalEvidenceReader
from agent.requests import InputMode, load_cases
from agent.temporal import Availability, TemporalPolicy, select_owned
import test_decision as fixtures


class GuardrailReleaseTests(unittest.TestCase):
    def test_release_guardrails_against_source_counts_and_worked_rows(self):
        reports = fixtures.source_lookup("secondary_reports")
        outcomes = fixtures.source_lookup("outcome_reports")
        with (fixtures.RELEASE / "sample_output.csv").open(encoding="utf-8", newline="") as file:
            worked = {r["case_id"]: json.loads(r["decision_metrics_json"], parse_float=Decimal)
                      for r in csv.DictReader(file)}
        dataset = Dataset(fixtures.RELEASE)
        checked = 0
        total = Counter()
        audit_results = {}
        minimum_cases = set()
        with open_evidence(dataset) as reader:
            for mode, case_count in ((InputMode.SCORED, 500), (InputMode.SAMPLE, 37)):
                registry = load_cases(dataset, mode=mode)
                self.assertEqual(len(registry), case_count)
                route = RelationalEvidenceReader(reader, registry)
                for case in registry:
                    evidence = select_owned(TemporalPolicy(case), route.owned(case))
                    metrics = calculate_case(evidence)
                    evaluated = validate_case(evidence, metrics)
                    req = case.request
                    for key, check in evaluated.items():
                        coverage = metrics.placements[key].secondary.coverage
                        candidate = None
                        if len(coverage.all_delivery_ids) == 1:
                            rows = reports[coverage.all_delivery_ids[0]]
                            candidate = max((r for r in rows if r["metric"] == req.secondary_metric
                                             and r["reported_on"] <= req.as_of.isoformat()),
                                            key=lambda r: r["reported_on"], default=None)
                        if not candidate:
                            expected, status = None, "unavailable"
                        elif candidate["numerator"] is None:
                            expected, status = None, "pending" if candidate["settles_on"] else "unavailable"
                        elif not candidate["denominator"]:
                            expected, status = None, "unavailable"
                        else:
                            ratio = Fraction(100 * candidate["numerator"], candidate["denominator"])
                            limit = Fraction(req.secondary_limit_pct)
                            expected = ratio <= limit if req.secondary_operator.value == "<=" else ratio >= limit
                            status = "confirmed"
                        with self.subTest(case=req.case_id, key=key):
                            self.assertIs(check.secondary.meets_limit, expected)
                            self.assertEqual(check.secondary.metric.status, status)
                            if candidate:
                                self.assertEqual(check.secondary.metric.timings[0].report_id,
                                                 candidate["report_id"])
                        total[mode.value, check.secondary.verdict.value] += 1
                        if check.minimum_outcomes:
                            minimum_cases.add(req.case_id)
                            floor = check.minimum_outcomes
                            count = int(re.search(r"Require at least (\d+) confirmed outcomes", req.question)[1])
                            self.assertEqual(floor.required, count)
                            if len(coverage.all_delivery_ids) == 1:
                                event = max((
                                    row for row in outcomes[coverage.all_delivery_ids[0]]
                                    if row["event"] == req.success_event and row["stage"] == "outcome"
                                    and row["reported_on"] <= req.as_of.isoformat()
                                ), key=lambda row: row["reported_on"], default=None)
                                if event and event["settles_on"] is None and event["count"] is not None:
                                    self.assertEqual(floor.settled, event["count"])
                                    self.assertIs(floor.verdict, Verdict.PASS if event["count"] >= count else Verdict.FAIL)
                                else:
                                    self.assertIs(floor.verdict, Verdict.UNKNOWN)
                        if check.signed_audit:
                            audit_results[req.case_id] = check.signed_audit
                            self.assertIsNone(check.secondary.meets_limit)
                    if mode is InputMode.SAMPLE:
                        for item in worked[req.case_id]:
                            got = evaluated[item["scope"]["scope_id"], item["ad_variant_id"]]
                            self.assertEqual(got.primary.fields(), item["primary"])
                            fields = got.secondary.fields()
                            self.assertEqual(fields, {key: item["secondary"][key] for key in fields})
                            for field in ("numerator", "denominator"):
                                if field in item["secondary"]:
                                    report_id = got.secondary.metric.timings[0].report_id
                                    delivery_id = got.secondary.metric.timings[0].delivery_id
                                    record = next(r for r in reports[delivery_id] if r["report_id"] == report_id)
                                    self.assertEqual(record[field], item["secondary"][field])
                            checked += 1
        self.assertEqual(checked, 270)
        self.assertEqual(len(minimum_cases), 40)
        self.assertEqual(sum(total.values()), 2100)
        self.assertEqual(set(audit_results), {"case_642", "case_643"})
        for case, low, high, verdict in (
            ("case_642", 0, 2, Verdict.PASS), ("case_643", 1, 3, Verdict.FAIL),
        ):
            bound = audit_results[case]
            self.assertEqual((bound.lower.exact, bound.upper.exact, bound.guardrail.verdict),
                             (low, high, verdict))
            self.assertIsNone(bound.guardrail.metric.value)
            self.assertEqual(bound.guardrail.basis, GuardrailBasis.SIGNED_WORST_CASE)


class GuardrailUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.SyntheticCalculationTests.setUpClass()

    def setUp(self):
        self.fixture = fixtures.SyntheticCalculationTests()

    def test_inclusive_exact_boundary_in_both_directions(self):
        for operator, expected in (("<=", (Verdict.PASS, Verdict.PASS, Verdict.FAIL)),
                                   (">=", (Verdict.FAIL, Verdict.PASS, Verdict.PASS))):
            evidence, _ = self.fixture.packet()
            context = replace(evidence.context, request=replace(
                evidence.context.request, secondary_operator=fixtures.SecondaryOperator(operator),
                secondary_limit_pct=Decimal("10"),
            ))
            placement = calculate_cohort(evidence, ("first",))
            for n, outcome in zip((9999, 10000, 10001), expected, strict=True):
                ratio = Ratio(n, 1000)
                result = evaluate_guardrail(
                    replace(placement.secondary, ratio=ratio, value=ratio.value), context,
                )
                self.assertEqual(result.verdict, outcome)
                self.assertEqual(result.metric.value, Decimal("10.00"))
                self.assertEqual(result.exact_headroom,
                                 (10 - ratio.exact) if operator == "<=" else (ratio.exact - 10))

    def test_all_five_statuses_and_no_unknown_auto_pass(self):
        evidence, _ = self.fixture.packet()
        metric = calculate_cohort(evidence, ("first",)).secondary
        zero = replace(metric, ratio=Ratio(0, 10), value=0)
        self.assertEqual(metric_status(zero).status, MetricStatus.CONFIRMED)
        self.assertEqual(json.loads(metric_json(metric_status(zero)))["value"], 0)
        for internal, official in (
            (MetricState.MISSING, MetricStatus.UNAVAILABLE),
            (MetricState.UNDEFINED, MetricStatus.UNAVAILABLE),
            (MetricState.PROVISIONAL, MetricStatus.UNAVAILABLE),
            (MetricState.PENDING, MetricStatus.PENDING),
            (MetricState.PARTIAL, MetricStatus.UNAVAILABLE),
            (MetricState.INCOMPATIBLE, MetricStatus.UNAVAILABLE),
        ):
            result = evaluate_guardrail(replace(metric, state=internal, ratio=None, value=None), evidence.context)
            self.assertEqual(result.metric.status, official)
            self.assertEqual(result.verdict, Verdict.UNKNOWN)
            self.assertIsNone(json.loads(metric_json(result))["value"])
            self.assertIsNone(json.loads(metric_json(result))["meets_limit"])
        partial = replace(metric, state=MetricState.PROVISIONAL, ratio=None, value=None,
                          coverage=replace(metric.coverage, excluded=(ExcludedEvidence("first", "partial_window"),)))
        self.assertEqual(metric_status(partial).status, MetricStatus.PARTIAL_WINDOW)
        forecast = evaluate_projected(evidence.context, 1, 100, source_ids=("signed_projection",))
        self.assertEqual(forecast.metric.status, MetricStatus.PROJECTED)
        self.assertEqual(forecast.basis, GuardrailBasis.PROJECTED)
        self.assertIsNone(evaluate_projected(evidence.context, 0, 0, source_ids=("future",)).meets_limit)
        with self.assertRaises(ValueError):
            metric_status(replace(metric, ratio=None, value=Decimal("NaN")))

    def test_pooling_and_minimum_counts_require_explicit_complete_evidence(self):
        evidence, proof = self.fixture.packet(question="Require at least 6 confirmed outcomes before funding an unproven option.")
        unverified = calculate_cohort(evidence, ("first", "second"))
        approved = calculate_cohort(evidence, ("first", "second"), pooling=proof)
        self.assertEqual(evaluate_guardrail(unverified.secondary, evidence.context).verdict, Verdict.UNKNOWN)
        self.assertEqual(evaluate_guardrail(approved.secondary, evidence.context).verdict, Verdict.FAIL)
        self.assertEqual(minimum_outcomes(approved.metrics["max_confirmed_outcomes"], evidence.context).verdict,
                         Verdict.PASS)
        self.assertEqual(minimum_outcomes(unverified.metrics["max_confirmed_outcomes"], evidence.context).verdict,
                         Verdict.UNKNOWN)
