"""Component acceptance for the host optimizer using released packets and exact small oracles."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from fractions import Fraction
from itertools import product
from pathlib import Path
from random import Random
import csv
import json
import sqlite3
import unittest

from agent.constraints import Capacity, Eligibility
from agent.evidence import Dataset, open_evidence
from agent.optimization_model import Choice, Leg, Problem, Resource
from agent.optimization_search import SearchLimit, solve
from agent.optimization_sensitivity import fixed_denominator_sensitivity, net_sensitivity
from agent.optimization_verify import verify_optimization
from agent.optimizer import BudgetOptimizer, RolloutScenario
from agent.provenance import SourceRef, request_ref, result_digest
from agent.requests import InputMode, SecondaryOperator, load_cases
from agent.services import Allocation, ForecastInput, OptimizationInput, Placement, RolloutPolicy
from agent.tools import EvidenceTools


RELEASE = Path(__file__).resolve().parents[1] / "dataset"


class OptimizerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = Dataset(RELEASE)
        manager = open_evidence(cls.dataset)
        cls.reader = manager.__enter__()
        cls.addClassCleanup(manager.__exit__, None, None, None)
        cls.registries = {mode: load_cases(cls.dataset, mode=mode) for mode in InputMode}
        cls.tools = {mode: EvidenceTools(cls.dataset, cls.reader, registry)
                     for mode, registry in cls.registries.items()}
        cls.optimizer = BudgetOptimizer()

    def inputs(self, case_id, mode=InputMode.SCORED, *, days=0, comparisons=False):
        context = self.registries[mode].case(case_id)
        horizon = context.request.as_of + timedelta(days=days) if days is not None else None
        case = self.tools[mode].bind(context, authorized_rollout_on=horizon)
        return OptimizationInput(case.constraint_packet(),
                                 comparisons=case.comparison_evidence() if comparisons else ())

    def decision(self, inputs):
        result = self.optimizer.optimize(inputs)
        self.assertEqual(result.status, "verified", result.diagnostics)
        self.assertEqual(verify_optimization(inputs, result), ())
        return result

    def test_selected_worked_examples_match_scopes_amounts_and_residual(self):
        ids = {"case_01", "case_03", "case_05", "case_06", "case_11", "case_12", "case_13", "case_16",
               "case_21", "case_25", "case_26", "case_27", "case_32", "case_33", "case_34", "case_636", "case_637"}
        with (RELEASE / "sample_output.csv").open(newline="", encoding="utf-8") as file:
            expected = {row["case_id"]: row for row in csv.DictReader(file)}
        for case_id in sorted(ids):
            with self.subTest(case_id=case_id):
                result = self.decision(self.inputs(case_id, InputMode.SAMPLE, comparisons=True))
                row = expected[case_id]
                observed = [a.published_fields() for a in result.allocations]
                planned = json.loads(row["allocations_json"], parse_float=D)
                key = lambda a: (a["scope"]["scope_id"], a["ad_variant_id"])
                self.assertEqual(sorted(observed, key=key), sorted(planned, key=key))
                if case_id in {"case_16", "case_26"}:
                    self.assertEqual(observed, planned)
                self.assertEqual(result.unallocated_usd, D(row["unallocated_budget_usd"]))

    def test_spend_clearance_does_not_infer_units_or_admit_future_terms(self):
        inputs = self.inputs("case_01", InputMode.SAMPLE)
        target = next(x for x in inputs.constraints.placements if x.scope.scope_id == "scope_110" and x.ad_id == "ad_12")
        self.assertEqual(target.eligibility, Eligibility.UNRESOLVED)
        self.assertIsNone(target.ad_limit.selected.capacity.unit)
        approved = self.decision(inputs)
        self.assertIn(Allocation(Placement("scope_110", "ad_12"), D(55)), approved.allocations)
        self.assertIn("ad-limit_01", {source.source_id for projection in approved.projections
                                      for source in projection.sources})
        no_approval = replace(target.ad_limit.selected.source, text="Capacity is listed in the booking sheet.")
        future = inputs.constraints.context.request.as_of + timedelta(days=1)
        for term, changes in ((no_approval, {}), (target.ad_limit.selected.source, {"reported_on": future})):
            with self.subTest(changes=changes):
                limit = replace(target.ad_limit.selected, source=term, **changes)
                altered = replace(target, ad_limit=replace(target.ad_limit, selected=limit))
                packet = replace(inputs.constraints, placements=tuple(
                    altered if x is target else x for x in inputs.constraints.placements))
                held = self.decision(replace(inputs, constraints=packet))
                self.assertEqual(held.unallocated_usd, D(70))
                self.assertNotIn(Placement("scope_110", "ad_12"), {a.placement for a in held.allocations})

    def test_signed_bookings_and_value_reversal(self):
        expected = {
            "case_54": ("ad_41", D(150), D(10), Fraction(11)),
            "case_59": ("ad_101", D(135), D(0), Fraction(4665, 100)),
            "case_36": ("ad_09", D(125), D(0), Fraction(537875, 1197)),
            "case_532": ("ad_11", D(125), D(0), Fraction(3685875, 10513)),
        }
        for case_id, (ad, amount, residual, value) in expected.items():
            with self.subTest(case_id=case_id):
                result = self.decision(self.inputs(case_id))
                self.assertEqual([(x.placement.ad_id, x.amount_usd) for x in result.allocations], [(ad, amount)])
                self.assertEqual((result.unallocated_usd, result.objective_value), (residual, value))
                self.assertEqual(result.proof, "bounded_binary_enumeration")
        no_buy = self.decision(self.inputs("case_470"))
        self.assertEqual((no_buy.allocations, no_buy.unallocated_usd), ((), D(135)))
        self.assertIn("verified_zero_commitment", no_buy.diagnostics)
        self.assertEqual([x.projections[0].net_value_usd for x in no_buy.booking_assessments],
                         [Fraction(-3525, 100), Fraction(-44)])
        # Resolve the exact scoped key from the booking ledger, never from the variant alone.
        target = no_buy.booking_assessments[0].projections[0].placement
        hypothetical = self.optimizer.counterfactual(self.inputs("case_470"), RolloutScenario(
            unit_value_deltas_usd=((target, D(3)),),
        ))
        self.assertEqual(hypothetical.hypothetical.objective_value, Fraction(2175, 100))

    def test_discrete_portfolio_local_guardrail_and_overlap(self):
        for case_id, residual, outcome, numerator, denominator in (
            ("case_293", 0, 20, 4, 40), ("case_442", 20, 17, 2, 30),
        ):
            with self.subTest(case_id=case_id):
                inputs = self.inputs(case_id, days=1)
                result = self.decision(inputs)
                self.assertEqual((result.unallocated_usd, result.objective_value), (residual, outcome))
                self.assertEqual(sum(x.secondary_numerator for x in result.projections), numerator)
                self.assertEqual(sum(x.secondary_denominator for x in result.projections), denominator)
                self.assertEqual(len(result.forecast_bounds), 6)
                self.assertIn("infeasible_selection", verify_optimization(inputs, replace(
                    result, selections=(("option:Boston", 1), ("option:Seattle", 1), ("option:bundle", 1)))))
        inputs = self.inputs("case_442", days=1)
        result = self.decision(inputs)
        self.assertIn("infeasible_selection", verify_optimization(inputs, replace(
            result, selections=(("option:Boston", 1), ("option:Seattle", 1)))))

    def test_shared_cap_cutoff_and_hypothetical_budget(self):
        for case_id, residual in (("case_82", D(15)), ("case_165", D(0))):
            result = self.decision(self.inputs(case_id))
            self.assertEqual(result.unallocated_usd, residual)
            self.assertTrue(any(row.label.startswith("shared_cap:") and row.slack == 0
                                for row in result.binding_constraints))
        inputs = self.inputs("case_82")
        base = self.decision(inputs)
        shared = next(r.label for r in base.constraint_slacks if r.label.startswith("shared_cap:"))
        scenario = self.optimizer.counterfactual(inputs, RolloutScenario(
            budget_usd=D(140), spend_caps_usd=((shared, D(125)),)))
        self.assertEqual(scenario.base, base)
        self.assertTrue(scenario.allocation_changes)
        self.assertEqual(scenario.hypothetical.unallocated_usd, D(15))
        self.assertIn("hypothetical_only_original_authorization_retained", scenario.hypothetical.diagnostics)
        undated = self.decision(self.inputs("case_82", days=None))
        self.assertFalse(undated.allocations)

    def test_audit_uses_worst_case_without_calling_pending_confirmed(self):
        for case_id, expected, lower, upper in (
            ("case_642", "ad_191", D(0), D(2)), ("case_643", "ad_107", D(1), D(3)),
        ):
            inputs = self.inputs(case_id)
            result = self.decision(inputs)
            self.assertEqual(result.allocations[0].placement.ad_id, expected)
            bound, = result.forecast_bounds
            self.assertEqual((bound.lower, bound.upper), (lower, upper))
            if case_id == "case_642":
                projection, = result.projections
                self.assertIsNone(projection.secondary_numerator)
                self.assertIsNone(projection.secondary_denominator)

    def test_comparison_rosters_require_complete_disjoint_owned_arms(self):
        valid = self.inputs("case_107", comparisons=True)
        result = self.decision(valid)
        treated, = result.projections
        self.assertEqual(treated.placement.ad_id, "ad_156")
        self.assertIn("ab-test_107", {source.source_id for source in treated.sources})
        unpooled = self.decision(replace(valid, comparisons=()))
        self.assertNotIn("ad_156", {p.placement.ad_id for p in unpooled.projections})
        unverified = self.decision(self.inputs("case_596", comparisons=True))
        self.assertNotIn("ad_156", {p.placement.ad_id for p in unverified.projections})

    def test_raw_read_only_sql_reconstructs_revised_whole_booking(self):
        inputs = self.inputs("case_54")
        request = inputs.constraints.context.request
        result = self.decision(inputs)
        queries = (
            ("ad_limits", """SELECT max_spend_usd FROM ad_limits WHERE scope_id = ? AND ad_id = ?
                              AND reported_on <= ? AND effective_on <= ?
                              ORDER BY effective_on DESC, reported_on DESC LIMIT 1"""),
            ("delivery_report", """SELECT delivery_id, spend_usd FROM delivery_report
                                    WHERE scope_id = ? AND ad_id = ? AND delivery_date <= ?"""),
        )

        def read(table, statement, args):
            connection = sqlite3.connect((RELEASE / f"{table}.sqlite").as_uri() + "?mode=ro", uri=True)
            try:
                return connection.execute(statement, args).fetchall()
            finally:
                connection.close()

        expected = []
        day = request.as_of.isoformat()
        for ad in ("ad_41", "ad_42"):
            ((price,),) = read(*queries[0], ("scope_336", ad, day, day))
            ((delivery, spend),) = read(*queries[1], ("scope_336", ad, day))
            counts = read("outcome_reports", """SELECT count FROM outcome_reports
                          WHERE delivery_id = ? AND event = ? AND reported_on <= ? AND settles_on IS NULL
                          ORDER BY reported_on DESC""", (delivery, request.success_event, day))
            ((n, d),) = read("secondary_reports", """SELECT numerator, denominator FROM secondary_reports
                            WHERE delivery_id = ? AND metric = ? AND reported_on <= ? AND settles_on IS NULL
                            ORDER BY reported_on DESC LIMIT 1""", (delivery, request.secondary_metric, day))
            self.assertLessEqual(100 * n, d * request.secondary_limit_pct)
            expected.append((Fraction(str(price)) * counts[0][0] // Fraction(str(spend)), ad, D(str(price))))
        self.assertEqual(sorted(expected), [(7, "ad_42", D(71)), (11, "ad_41", D(150))])
        outcomes, ad, price = max(expected)
        self.assertEqual((result.objective_value, result.allocations[0].placement.ad_id,
                          result.allocations[0].amount_usd), (outcomes, ad, price))

    def test_capacity_units_confirmed_floor_and_scoped_minimum(self):
        floor = self.decision(self.inputs("case_139"))
        self.assertTrue(any(x.reason == "minimum_confirmed_outcomes_not_met" for x in floor.exclusions))
        inputs = self.inputs("case_26", InputMode.SAMPLE)
        item = next(x for x in inputs.constraints.placements if x.scope.scope_id == "scope_70" and x.ad_id == "ad_120")
        selected = item.ad_limit.selected
        target = Placement(item.scope.scope_id, item.ad_id)
        for unit, allowed in (("qualifying outcomes", True), ("eligible recipients", False)):
            capacity = Capacity(1, unit, selected.effective_on, None)
            altered = replace(item, ad_limit=replace(item.ad_limit, selected=replace(selected, capacity=capacity)))
            packet = replace(inputs.constraints, placements=tuple(
                altered if p is item else p for p in inputs.constraints.placements))
            result = self.decision(replace(inputs, constraints=packet))
            projections = [p for p in result.projections if p.placement == target]
            self.assertEqual(bool(projections), allowed)
            if allowed:
                self.assertLessEqual(projections[0].qualifying_outcomes, 1)
        one_scope = RolloutPolicy(maximum_placements=1, sources=(request_ref(inputs.constraints.context, "question"),),
                                  scope_minimums_usd=(("scope_70", D(20)),))
        constrained = self.decision(replace(inputs, policy=one_scope))
        allocation, = constrained.allocations
        self.assertEqual(allocation.placement.scope_id, "scope_70")

    def test_rollout_first_preserves_proposed_test_cash_separately(self):
        results = []
        for case_id in ("case_636", "case_637"):
            inputs = self.inputs(case_id, InputMode.SAMPLE)
            result = self.decision(inputs)
            quote, = [q.ingredients for q in inputs.constraints.testing_quotes if q.placement_key is None]
            estimate = quote.media_per_arm_usd * 2 + (quote.fee_usd or 0)
            results.append(result.unallocated_usd - estimate)
        self.assertEqual(results, [D(10), D(-20)])

    def test_minimum_ratio_domain_and_policy_sources(self):
        inputs = self.inputs("case_16", InputMode.SAMPLE)
        req = request_ref(inputs.constraints.context, "question")
        policy = RolloutPolicy("minimum_cost", minimum_spend_usd=D(1), sources=(req,))
        solved = self.decision(replace(inputs, policy=policy))
        self.assertEqual([(a.placement.ad_id, a.amount_usd) for a in solved.allocations], [("ad_69", D(1))])
        self.assertEqual(solved.objective_value, Fraction(29, 8))
        impossible = replace(policy, minimum_spend_usd=D(1000))
        self.assertEqual(self.optimizer.optimize(replace(inputs, policy=impossible)).status, "infeasible")
        foreign = replace(policy, sources=(SourceRef("ads", ("unknown_ad",), "Wrong case"),))
        self.assertEqual(self.optimizer.optimize(replace(inputs, policy=foreign)).status, "unavailable")

    def test_adversarial_plan_mutations_and_stable_digest(self):
        inputs = self.inputs("case_26", InputMode.SAMPLE)
        base = self.decision(inputs)
        mutated = replace(inputs.constraints, placements=tuple(reversed(inputs.constraints.placements)),
                          scopes=tuple(reversed(inputs.constraints.scopes)))
        self.assertEqual(result_digest(self.decision(replace(inputs, constraints=mutated))), result_digest(base))
        duplicate = replace(base, allocations=base.allocations + base.allocations[:1])
        self.assertIn("allocations_disagree_with_selections", verify_optimization(inputs, duplicate))
        over = replace(base, selections=((base.selections[0][0], 100_000),))
        self.assertIn("infeasible_selection", verify_optimization(inputs, over))
        noncent = replace(base, allocations=(replace(base.allocations[0], amount_usd=D("1.001")),))
        self.assertIn("invalid_allocation_amount", verify_optimization(inputs, noncent))
        foreign = replace(base, selections=(("divisible:peer:foreign", 1),))
        self.assertIn("invalid_selection_ids", verify_optimization(inputs, foreign))
        fake = replace(base.projections[0], qualifying_outcomes=Fraction(1000))
        self.assertIn("projection_disagrees_with_selections",
                      verify_optimization(inputs, replace(base, projections=(fake, *base.projections[1:]))))
        unknown = ForecastInput(base.allocations[0].placement, "cost_per_outcome", D(0), D(1),
                                "USD", (), "unsupported_interval")
        unverified = self.decision(replace(inputs, forecasts=(unknown,)))
        self.assertTrue(any(line.startswith("forecast_bound_unverified") for line in unverified.diagnostics))

    def test_exact_sensitivity_closed_bounds_and_break_even(self):
        upper = fixed_denominator_sensitivity(1, 23, D(6), SecondaryOperator.AT_MOST, event_delta=1)
        self.assertEqual(upper.event_boundary, 1)
        self.assertFalse(upper.changed_passes)
        at_limit = fixed_denominator_sensitivity(47, 50, D(94), SecondaryOperator.AT_LEAST, event_delta=-1)
        self.assertEqual(at_limit.headroom_points, 0)
        self.assertEqual(at_limit.event_boundary, 47)
        self.assertFalse(at_limit.changed_passes)
        for observed, passed in ((46, False), (47, True), (48, True)):
            self.assertEqual(fixed_denominator_sensitivity(observed, 50, D(94),
                             SecondaryOperator.AT_LEAST).changed_passes, passed)
        for observed, passed in ((4, True), (5, True), (6, False)):
            self.assertEqual(fixed_denominator_sensitivity(observed, 50, D(10),
                             SecondaryOperator.AT_MOST).changed_passes, passed)
        net = net_sensitivity(Fraction(16), D(52), D(42), D(0), reversed_outcomes=1,
                              alternative_net_usd=Fraction(536))
        self.assertEqual((net.net_usd, net.changed_net_usd, net.break_even_unit_value_usd,
                          net.tie_unit_value_usd), (620, 578, Fraction(13, 4), Fraction(147, 4)))

    def test_branch_and_bound_matches_independent_grid(self):
        source = self.inputs("case_03", InputMode.SAMPLE)
        rng = Random(423)
        proofs = Counter()
        for example in range(60):
            with self.subTest(example=example):
                places = tuple(Placement("scope", f"ad_{i}") for i in range(3))
                returns = [Fraction(rng.randint(1, 12), rng.randint(1, 7)) for _ in places]
                lower = (1, 1 if example == 0 else rng.randint(1, 3), 1)
                upper = (6, 6, 6)
                budgets = (12, 6, 6)
                groups = ((0, 1, 2), (0, 1), (0, 2))
                if example == 0:
                    returns = [Fraction(9), Fraction(8), Fraction(8)]  # Greedy's shared middle loses.
                choices = tuple(Choice(str(i), (Leg(p, 1, q, None, None, None, "fixture", ()),), hi, lo)
                                for i, (p, q, hi, lo) in enumerate(zip(places, returns, upper, lower, strict=True)))
                constraints = tuple(Resource(str(i), tuple((g, Fraction(1)) for g in group), Fraction(cap),
                                             tuple(places[g] for g in group), (), "cents")
                                    for i, (group, cap) in enumerate(zip(groups, budgets, strict=True)))
                problem = Problem(source, budgets[0], "total_outcomes", choices, constraints, (), ())
                observed, proof = solve(problem, 20_000)
                proofs[proof] += 1
                order = sorted(range(3), key=lambda i: (-returns[i], i))
                expected = max(
                    (xs for xs in product(range(7), repeat=3)
                     if sum(xs) <= 12 and xs[0] + xs[1] <= 6 and xs[0] + xs[2] <= 6
                     and all(x == 0 or x >= lo for x, lo in zip(xs, lower, strict=True))),
                    key=lambda xs: (sum(x * q for x, q in zip(xs, returns, strict=True)), -sum(xs),
                                    *(xs[i] for i in order)),
                )
                self.assertEqual(observed, expected)
                if example == 0:
                    self.assertEqual(observed, (0, 6, 6))
                    with self.assertRaises(SearchLimit):
                        solve(problem, 1)
        self.assertGreater(proofs["bounded_integer_search"], 0)
