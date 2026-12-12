"""Independent arithmetic witnesses and synthetic calculation boundaries."""

from collections import Counter, defaultdict
import csv
from dataclasses import replace
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.decision import (
    MetricState, PoolingEvidence, calculate_case, calculate_cohort, compare_metrics,
    contribution, divide, event_bound, funnel_conversion, percent, present,
    remaining_budget, segment_cta_rate, sum_counts, sum_money,
)
from agent.evidence import Dataset, open_evidence
from agent.finances import FinancialBasis, FinancialTerms, reservation_terms, resolve_financial_terms
from agent.relational import AdEvidence, CaseRelationalEvidence, DeliveryEvidence, RelationalEvidenceReader, ScopeEvidence
from agent.requests import InputMode, Objective, SecondaryOperator, load_cases
from agent.temporal import SelectedPeerEvidence, TemporalPolicy, select_owned
import test_temporal as fixtures
from test_relational import source_rows


RELEASE = Path(__file__).resolve().parents[1] / "dataset"


def source_lookup(table):
    grouped = defaultdict(list)
    for row in source_rows(table):
        grouped[row["delivery_id"]].append(row)
    return grouped


def display_fraction(value):
    return Decimal(round(value * 100)) / 100 if value is not None else None


class ReleaseCalculationTests(unittest.TestCase):
    def test_release_and_all_worked_metric_rows_against_source_primitives(self):
        outcomes = source_lookup("outcome_reports")
        secondary = source_lookup("secondary_reports")
        deliveries = {r["delivery_id"]: r for r in source_rows("delivery_report")}
        worked = {}
        with (RELEASE / "sample_output.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                worked[row["case_id"]] = row
        self.assertEqual(len(worked), 37)
        checked = Counter()
        changed = Counter()
        held_finance = Counter()
        limits = [row for row in source_rows("ad_limits")
                  if "Use these terms for this reservation only." in row["reason"]]
        ds = Dataset(RELEASE)
        with open_evidence(ds) as reader:
            for mode, case_count, d_count, expected_spend in (
                (InputMode.SCORED, 500, 1584, Decimal("1048379.31")),
                (InputMode.SAMPLE, 37, 526, Decimal("34548.00")),
            ):
                registry = load_cases(ds, mode=mode)
                route = RelationalEvidenceReader(reader, registry)
                self.assertEqual(len(registry), case_count)
                total = Decimal(0)
                seen = set()
                for case in registry:
                    req = case.request
                    packet = select_owned(TemporalPolicy(case), route.owned(case))
                    with patch.object(reader, "query", side_effect=AssertionError("arithmetic executed SQL")):
                        result = calculate_case(packet)
                    cutoff = req.as_of.isoformat()
                    groups = defaultdict(list)
                    for row in packet.deliveries:
                        d = row.delivery
                        self.assertNotIn(d.delivery_id, seen)
                        seen.add(d.delivery_id)
                        raw = deliveries[d.delivery_id]
                        spend = Fraction(str(raw["spend_usd"]))
                        total += Decimal(str(raw["spend_usd"]))
                        out = sorted((x for x in outcomes[d.delivery_id]
                                      if x["stage"] == "outcome" and x["event"] == req.success_event
                                      and x["reported_on"] <= cutoff), key=lambda x: x["reported_on"])
                        sec = sorted((x for x in secondary[d.delivery_id]
                                      if x["metric"] == req.secondary_metric and x["reported_on"] <= cutoff),
                                     key=lambda x: x["reported_on"])
                        with self.subTest(case=req.case_id, delivery=d.delivery_id):
                            calculated = calculate_cohort(packet, (d.delivery_id,))
                            self.assertEqual(calculated.metrics["historical_spend"].value, Decimal(str(raw["spend_usd"])))
                            outcome, second = (out[-1] if out else None), (sec[-1] if sec else None)
                            count = outcome["count"] if outcome else None
                            note = (outcome["measurement_definition"] or "") if outcome else ""
                            if "Operational dashboard export" in note:
                                count = None
                                changed["provisional"] += 1
                            elif out and any(r["measurement_definition"] != outcome["measurement_definition"] for r in out[:-1]):
                                changed["latest_qualifying"] += 1
                            metric_count = calculated.metrics["max_confirmed_outcomes"]
                            self.assertEqual(metric_count.value, count)
                            cost = calculated.metrics["cost_per_outcome"]
                            if count:
                                self.assertEqual(cost.ratio.exact, spend / count)
                            else:
                                self.assertIsNone(cost.value)
                            expected_sec = (
                                Fraction(100 * second["numerator"], second["denominator"])
                                if second and second["numerator"] is not None and second["denominator"] else None
                            )
                            self.assertEqual(calculated.secondary.ratio.exact if calculated.secondary.ratio else None,
                                             expected_sec)
                            if count is not None:
                                self.assertEqual(metric_count.coverage.selected_report_ids, (outcome["report_id"],))
                            if expected_sec is not None:
                                self.assertEqual(calculated.secondary.coverage.selected_report_ids,
                                                 (second["report_id"],))
                            groups[d.scope_id, d.ad_id].append((spend, count, expected_sec))
                    self.assertEqual(result.historical_spend_usd,
                                     sum((Decimal(str(deliveries[r.delivery.delivery_id]["spend_usd"]))
                                          for r in packet.deliveries), Decimal(0)))

                    if req.objective is Objective.NET_VALUE and req.outcome_value_usd is None:
                        if "reservations are full-budget alternatives" in req.question:
                            held_finance["reservation"] += 1
                            verified_quotes = 0
                            for (scope_id, ad_id), item in result.placements.items():
                                self.assertEqual(item.financial.reason, "reservation_only")
                                self.assertIsNone(item.primary.value)
                                versions = [l for l in limits if (l["scope_id"], l["ad_id"]) == (scope_id, ad_id)
                                            and l["reported_on"] <= cutoff and l["effective_on"] <= cutoff]
                                if not versions:
                                    continue
                                latest = max(versions, key=lambda l: (l["effective_on"], l["reported_on"]))
                                quote = reservation_terms(
                                    case_id=req.case_id, ad_id=ad_id, source_id=latest["limit_id"],
                                    source_text=latest["reason"],
                                    reported_on=date.fromisoformat(latest["reported_on"]),
                                    effective_on=date.fromisoformat(latest["effective_on"]),
                                    incentive=req.incentive_cost_usd,
                                )
                                self.assertEqual(quote.basis, FinancialBasis.RESERVATION_ONLY)
                                self.assertEqual(quote.reservation_price,
                                                 Decimal(latest["reason"].split("$")[1].split()[0]))
                                verified_quotes += 1
                            self.assertEqual(verified_quotes, 2)
                        else:
                            held_finance["dated"] += 1
                            sentence = req.question.split("The signed contribution terms published and effective on ")[1]
                            signed_day, prices = sentence.split(" are ", 1)
                            self.assertLessEqual(signed_day, cutoff)
                            first_price, second_price = prices.split(" and $", 1)
                            first_amount, first_ad = first_price[1:].split(" per qualifying unit for ")
                            second_amount, end = second_price.split(" for ", 1)
                            amounts = {first_ad: Decimal(first_amount), end.split(".")[0]: Decimal(second_amount)}
                            for (_, ad_id), item in result.placements.items():
                                self.assertEqual(item.financial.terms.unit_value, amounts[ad_id])
                                self.assertEqual(item.financial.terms.effective_on.isoformat(), signed_day)
                                self.assertIn(item.financial.terms.source_text, req.question)
                                count = item.metrics["max_confirmed_outcomes"].value
                                if count is not None:
                                    spend = item.metrics["historical_spend"].value
                                    self.assertEqual(item.primary.value, count * amounts[ad_id] - spend)

                    example = worked.get(req.case_id)
                    expected_metrics = () if example is None else json.loads(
                        example["decision_metrics_json"], parse_float=Decimal
                    )
                    for expected in expected_metrics:
                        key = expected["scope"]["scope_id"], expected["ad_variant_id"]
                        item = result.placements[key]
                        independently_read, = groups[key]
                        spend, count, secondary_fraction = independently_read
                        if req.objective is Objective.NET_VALUE and count is not None:
                            primary = count * Fraction(req.outcome_value_usd) - spend
                            self.assertEqual(item.metrics["net_per_media_dollar"].ratio.exact, primary / spend)
                            self.assertEqual(item.metrics["one_reversal_delta"].value, -req.outcome_value_usd)
                        elif req.objective is Objective.COST_PER_OUTCOME:
                            primary = spend / count if count else None
                        else:
                            primary = Fraction(count) if count is not None else None
                        self.assertEqual(display_fraction(primary), expected["primary"]["value"])
                        self.assertEqual(display_fraction(secondary_fraction), expected["secondary"]["value"])
                        self.assertEqual(present(item.primary.ratio or item.primary.value), expected["primary"]["value"])
                        self.assertEqual(present(item.secondary.ratio or item.secondary.value), expected["secondary"]["value"])
                        if "spend_usd" in expected:
                            self.assertEqual(item.metrics["historical_spend"].value, expected["spend_usd"])
                            checked["spend"] += 1
                        if "qualifying_outcomes" in expected:
                            self.assertEqual(item.metrics["max_confirmed_outcomes"].value, expected["qualifying_outcomes"])
                            checked["outcomes"] += 1
                        checked["primary"] += 1
                        checked["secondary"] += 1
                        checked["numerical_values"] += sum(expected[k]["value"] is not None
                                                           for k in ("primary", "secondary"))
                    if example is not None:
                        allocations = tuple(Decimal(row["allocation_usd"]) for row in
                                            json.loads(example["allocations_json"], parse_float=Decimal))
                        balance = Decimal(example["unallocated_budget_usd"])
                        self.assertEqual(Fraction(req.budget_usd) - sum(map(Fraction, allocations)), Fraction(balance))
                        self.assertEqual(remaining_budget(req.budget_usd, allocations), balance)
                        checked["balances"] += 1
                self.assertEqual((len(seen), total), (d_count, expected_spend))
        self.assertEqual(checked, {"primary": 270, "secondary": 270, "numerical_values": 476,
                                   "spend": 266, "outcomes": 266, "balances": 37})
        self.assertEqual(changed, {"provisional": 2, "latest_qualifying": 112})
        self.assertEqual(held_finance, {"dated": 6, "reservation": 10})


class SyntheticCalculationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = next(iter(load_cases(Dataset(RELEASE))))

    def packet(self, *, outcome2=4, secondary2=5, definition2="Qualified cohort",
               spend2=Decimal("80"), objective=Objective.COST_PER_OUTCOME, value=None,
               incentive=None, question="Use observed delivery data.", window2=3):
        request = replace(self.template.request, as_of=date(2026, 12, 10), success_event="paid",
                          secondary_metric="reject", objective=objective, outcome_value_usd=value,
                          incentive_cost_usd=incentive, question=question)
        context = replace(self.template, request=request)
        scope = ScopeEvidence("scope", request.case_id, "US", "West", "audience", "Social", "feed",
                              None, None, "en", None, True, None)
        ad = AdEvidence("ad_7", request.campaign_id, "campaign", "Brand", None, None, "")
        raw = []
        for key, count, numerator, denominator, spend, note, window in (
            ("first", 2, 1, 3, Decimal("20"), "Qualified cohort", 3),
            ("second", outcome2, secondary2, 20, spend2, definition2, window2),
        ):
            delivery = DeliveryEvidence(
                key, "scope", "ad_7", date(2026, 12, 3), 100, 10, None, None, spend,
                (replace(fixtures.outcome(f"out_{key}", 9, count, definition=note), delivery_id=key),),
                (replace(fixtures.secondary(f"sec_{key}", 10, numerator, window=window,
                                           denominator=denominator), delivery_id=key),),
            )
            raw.append(delivery)
        evidence = select_owned(TemporalPolicy(context), CaseRelationalEvidence(context, (scope,), (ad,), tuple(raw)))
        proof = PoolingEvidence(request.case_id, ad.ad_id, ("first", "second"), "verified_disjoint_roster", True)
        return evidence, proof

    def test_f01_f02_f03_f04_pooling_sums_primitives_and_preserves_provenance(self):
        packet, proof = self.packet()
        result = calculate_cohort(packet, ("second", "first"), pooling=proof)
        self.assertEqual(result.primary.ratio.exact, Fraction(100, 6))
        self.assertEqual(result.primary.formula, "F04")
        self.assertEqual(result.metrics["max_confirmed_outcomes"].value, 6)
        self.assertEqual(result.secondary.ratio.exact, Fraction(600, 23))
        self.assertEqual(result.metrics["secondary_numerator"].value, 6)
        self.assertEqual(result.metrics["secondary_denominator"].value, 23)
        self.assertEqual(result.primary.coverage.selected_report_ids, ("out_first", "out_second"))
        self.assertEqual(result.primary.coverage.included_delivery_ids, ("first", "second"))
        self.assertEqual(result.primary.coverage.compatibility_source, "verified_disjoint_roster")
        self.assertEqual(result.metrics["outcomes_per_100_dollars"].ratio.exact, 6)
        single = calculate_cohort(packet, ("first",))
        self.assertEqual(single.primary.formula, "F01")
        self.assertEqual(single.secondary.formula, "F03")

    def test_duplicate_equal_spend_and_explicit_compatibility(self):
        packet, proof = self.packet(spend2=Decimal("20"))
        allowed = calculate_cohort(packet, ("first", "second"), pooling=proof)
        self.assertEqual(allowed.metrics["historical_spend"].value, 40)
        withheld = calculate_cohort(packet, ("first", "second"), pooling=replace(proof, disjoint=False))
        self.assertEqual(withheld.primary.state, MetricState.INCOMPATIBLE)
        self.assertEqual(withheld.metrics["ctr"].state, MetricState.INCOMPATIBLE)
        self.assertIsNone(withheld.primary.value)
        with self.assertRaisesRegex(ValueError, "unique"):
            calculate_cohort(packet, ("first", "first"), pooling=proof)
        with self.assertRaisesRegex(ValueError, "Owned"):
            calculate_case(SelectedPeerEvidence(packet.context, (), (), ()))

    def test_different_definitions_and_windows_are_not_pooled(self):
        packet, proof = self.packet(definition2="Another cohort", window2=7)
        result = calculate_cohort(packet, ("first", "second"), pooling=proof)
        self.assertEqual(result.primary.state, MetricState.INCOMPATIBLE)
        self.assertEqual(result.secondary.state, MetricState.INCOMPATIBLE)
        self.assertEqual({r.report_id for r in result.primary.coverage.excluded}, {"out_first", "out_second"})
        self.assertEqual(calculate_cohort(packet, ("second",)).primary.value, 20)

    def test_partial_uses_observed_spend_and_never_uses_pending_values(self):
        packet, proof = self.packet()
        second = packet.deliveries[1]
        pending_outcome = replace(second.outcome, availability=fixtures.Availability.PENDING)
        pending_secondary = replace(second.secondary, availability=fixtures.Availability.PROVISIONAL)
        packet = replace(packet, deliveries=(packet.deliveries[0], replace(
            second, outcome=pending_outcome, secondary=pending_secondary
        )))
        full = calculate_cohort(packet, ("first", "second"), pooling=proof)
        self.assertEqual(full.primary.state, MetricState.PENDING)
        self.assertEqual(full.secondary.state, MetricState.PROVISIONAL)
        self.assertEqual(full.primary.coverage.included_spend_usd, 0)
        partial = calculate_cohort(packet, ("first", "second"), pooling=proof, observed_only=True)
        self.assertEqual(partial.primary.state, MetricState.PARTIAL)
        self.assertEqual(partial.primary.ratio.exact, 10)
        self.assertEqual(partial.secondary.ratio.exact, Fraction(100, 3))
        self.assertEqual(partial.primary.coverage.historical_spend_usd, 100)
        self.assertEqual(partial.primary.coverage.included_spend_usd, 20)
        self.assertEqual(partial.primary.coverage.excluded[0].raw_report.count, 4)
        self.assertEqual(partial.primary.coverage.selected_report_ids, ("out_first",))

    def test_measured_zero_missing_and_undefined_arithmetic(self):
        packet, _ = self.packet(outcome2=0, secondary2=0, spend2=Decimal(0))
        second = calculate_cohort(packet, ("second",))
        self.assertEqual(second.metrics["max_confirmed_outcomes"].value, 0)
        self.assertEqual(second.primary.state, MetricState.UNDEFINED)
        self.assertEqual(second.metrics["outcomes_per_dollar"].state, MetricState.UNDEFINED)
        self.assertEqual(second.secondary.value, 0)
        self.assertEqual(second.metrics["cpc"].value, 0)
        packet, _ = self.packet(outcome2=None, secondary2=None)
        missing = calculate_cohort(packet, ("second",))
        self.assertEqual(missing.primary.state, MetricState.MISSING)
        self.assertEqual(missing.secondary.state, MetricState.MISSING)
        self.assertIsNone(missing.metrics["max_confirmed_outcomes"].value)
        free, _ = self.packet(outcome2=3, spend2=Decimal(0))
        free_metrics = calculate_cohort(free, ("second",))
        self.assertEqual(free_metrics.primary.value, 0)
        self.assertEqual(free_metrics.metrics["outcomes_per_dollar"].state, MetricState.UNDEFINED)
        self.assertIsNone(percent(0, 0))
        self.assertEqual(divide(0, 10).exact, 0)
        self.assertEqual(percent(0, 10).exact, 0)
        self.assertIsNone(divide(None, 10))

    def test_exact_precision_rounding_and_denominator_validation(self):
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(sum_money((Decimal("123456789012345678901234567890"), Decimal("0.01"))),
                             Decimal("123456789012345678901234567890.01"))
            self.assertEqual(present(divide(82, 16)), Decimal("5.12"))
            self.assertEqual(present(divide(206, 16)), Decimal("12.88"))
            self.assertEqual(divide(1, 3).exact, Fraction(1, 3))
        for value in (float(0.1), Decimal("NaN"), Decimal("Infinity")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                divide(value, 2)
        with self.assertRaises(ValueError):
            divide(1, -1)
        with self.assertRaises(ValueError):
            sum_counts((-1,))
        with self.assertRaises(ValueError):
            sum_money((Decimal("-0.01"),))
        self.assertIsInstance(json.loads(json.dumps({"display": str(present(divide(1, 3)))})),
                              dict)

    def test_f05_f06_and_unresolved_financial_inputs(self):
        packet, _ = self.packet(objective=Objective.NET_VALUE, value=Decimal("3.50"), incentive=Decimal("0.50"))
        result = calculate_cohort(packet, ("first",))
        self.assertEqual(result.metrics["gross_outcome_contribution"].value, Decimal("7.00"))
        self.assertEqual(result.primary.value, Decimal("-14.00"))
        self.assertEqual(result.metrics["net_per_media_dollar"].ratio.exact, Fraction(-7, 10))
        self.assertEqual(result.metrics["one_reversal_delta"].value, Decimal("-3"))
        packet, _ = self.packet(objective=Objective.NET_VALUE, value=Decimal(0), incentive=Decimal(0))
        self.assertEqual(calculate_cohort(packet, ("first",)).primary.value, Decimal("-20"))
        packet, _ = self.packet(objective=Objective.NET_VALUE)
        self.assertEqual(calculate_cohort(packet, ("first",)).primary.state, MetricState.UNRESOLVED_FINANCIAL)
        term = FinancialTerms(packet.context.request.case_id, "ad_7", Decimal(6), None,
                              FinancialBasis.BEFORE_INCENTIVE, "signed-row", "Before separate credit.")
        result = calculate_cohort(packet, ("first",), financial_terms=(term,))
        self.assertEqual(result.financial.reason, "missing_separate_incentive")
        self.assertIsNone(result.primary.value)
        with self.assertRaises(ValueError):
            contribution(2, Decimal(20), term)

    def test_dated_terms_future_conflicts_and_included_credits(self):
        packet, _ = self.packet(
            objective=Objective.NET_VALUE, question=(
                "The signed contribution terms published and effective on 2026-12-10 are "
                "$22 per qualifying unit for ad_7 and $25 for ad_8. "
                "These amounts already reflect returns and offer credits."
            ),
        )
        signed = calculate_cohort(packet, ("first",))
        self.assertEqual(signed.primary.value, 24)
        self.assertIsNone(signed.financial.terms.incentive)
        self.assertEqual(signed.financial.terms.effective_on, date(2026, 12, 10))
        self.assertIn("already reflect returns", signed.financial.terms.source_text)
        other = replace(signed.financial.terms, unit_value=Decimal(30), source_id="later",
                        reported_on=date(2026, 12, 11), effective_on=date(2026, 12, 11))
        self.assertEqual(calculate_cohort(packet, ("first",), financial_terms=(other,)).primary.value, 24)
        future_effective = replace(other, reported_on=date(2026, 12, 10))
        self.assertEqual(calculate_cohort(packet, ("first",), financial_terms=(future_effective,)).primary.value, 24)
        conflict = replace(other, reported_on=date(2026, 12, 10), effective_on=date(2026, 12, 10))
        self.assertEqual(resolve_financial_terms(packet.context, "ad_7", (conflict,)).reason,
                         "conflicting_unit_economics")
        reserved = reservation_terms(
            case_id=packet.context.request.case_id, ad_id="ad_7", source_id="cap_id",
            source_text="Signed account finance terms for this full $135 booking. Contribution is $9.20 per qualifying order.",
            reported_on=date(2026, 12, 9), effective_on=date(2026, 12, 9), incentive=Decimal("0.55"),
        )
        with self.assertRaisesRegex(ValueError, "Reservation"):
            contribution(1, Decimal(20), reserved)

    def test_f09_f10_f16_f17_and_percentage_points_are_distinct(self):
        self.assertEqual(remaining_budget(Decimal(180), (Decimal(55), Decimal(110))), 15)
        self.assertEqual(event_bound(Decimal(6), 23, SecondaryOperator.AT_MOST), 1)
        self.assertEqual(event_bound(Decimal(90), 23, SecondaryOperator.AT_LEAST), 21)
        self.assertEqual(segment_cta_rate(29, 549).exact, Fraction(2900, 549))
        self.assertEqual(funnel_conversion(50, 12, evidence_ref="matched funnel cohort").exact, 24)
        packet, _ = self.packet()
        first, second = (calculate_cohort(packet, (key,)) for key in ("first", "second"))
        change = compare_metrics(first.secondary, second.secondary, comparable_exposure_ref="paired exposure")
        self.assertEqual(change.exact_difference.exact, Fraction(-25, 3))
        self.assertEqual(change.relative_percent.exact, -25)
        self.assertEqual(change.percentage_points, change.absolute_difference)
        lift = compare_metrics(first.metrics["max_confirmed_outcomes"], second.metrics["max_confirmed_outcomes"],
                               comparable_exposure_ref="matched outcome exposure")
        self.assertEqual(lift.relative_percent.exact, 100)
        self.assertEqual(first.metrics["ctr"].value, 10)
        self.assertEqual(first.metrics["cpc"].value, 2)
        self.assertEqual(first.metrics["cpm"].value, 200)
        with self.assertRaisesRegex(ValueError, "independent"):
            compare_metrics(first.secondary, first.secondary, comparable_exposure_ref="overlap")

    def test_threshold_math_and_superseded_primitive_exclusion(self):
        packet, _ = self.packet()
        request = replace(packet.context.request, secondary_limit_pct=Decimal("33.33"))
        packet = replace(packet, context=replace(packet.context, request=request))
        d = packet.deliveries[0]
        packet = replace(packet, deliveries=(replace(d, outcome=replace(d.outcome,
                          superseded_report_ids=("higher_superseded",))), packet.deliveries[1]))
        result = calculate_cohort(packet, ("first",))
        self.assertEqual(result.secondary.ratio.exact, Fraction(100, 3))
        self.assertEqual(result.metrics["secondary_headroom"].ratio.exact, Fraction(-1, 300))
        self.assertEqual(present(result.metrics["secondary_headroom"].ratio), Decimal(0))
        self.assertEqual(result.primary.coverage.selected_report_ids, ("out_first",))
        self.assertEqual(result.metrics["max_confirmed_outcomes"].value, 2)
        selected = replace(d.outcome.selected, event="click")
        corrupted = replace(packet, deliveries=(replace(d, outcome=replace(d.outcome, selected=selected)),))
        with self.assertRaisesRegex(ValueError, "qualifying event"):
            calculate_case(corrupted)

    def test_pure_arithmetic_in_isolated_package_without_dataset(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(RELEASE.parent / "code" / "agent", root / "agent",
                            ignore=shutil.ignore_patterns("__pycache__"))
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c",
                 "import sys; sys.path.insert(0, sys.argv[1]); "
                 "from agent.decision import divide, present; "
                 "assert str(present(divide(82,16))) == '5.12'", str(root)],
                cwd=root, capture_output=True, text=True, check=False, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
