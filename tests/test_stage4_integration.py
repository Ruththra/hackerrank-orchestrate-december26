"""Test the rollout integration through the same runtime and provider protocol as live runs."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import unittest

from agent.evidence import Dataset, open_evidence
from agent.optimizer import BudgetOptimizer
from agent.requests import InputMode, load_cases
from agent.rollout import execute_rollout, rollout_date
from agent.runtime import CaseAgent, Completion, Limits
from agent.services import Allocation, Placement
from agent.tools import EvidenceTools, ToolName
from agent.trace import verify_replay

from test_stage3 import RELEASE, ScriptedModel, answer, call, draft, finish


class Stage4IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        cls.dataset = Dataset(RELEASE, "stage4-test-release")
        cls.reader = resources.enter_context(open_evidence(cls.dataset))
        cls.registries = {mode: load_cases(cls.dataset, mode=mode) for mode in InputMode}

    def bound(self, case_id, mode=InputMode.SCORED):
        registry = self.registries[mode]
        evidence = EvidenceTools(self.dataset, self.reader, registry)
        context = registry.case(case_id)
        return evidence, context, evidence.bind(context, authorized_rollout_on=rollout_date(context))

    @staticmethod
    def interpretation(context, *topics):
        return call(1, "interpret_request", requirements=[
            {"topic": topic, "question": question}
            for topic, question in zip(topics, context.request.question.split(". "), strict=False)
        ])

    def test_native_route_and_host_allocation_authority(self):
        evidence, context, _ = self.bound("case_01", InputMode.SAMPLE)

        def response(messages):
            displayed = next(json.loads(msg["content"])["host_verified_rollout"] for msg in messages
                             if msg["role"] == "user" and "host_verified_rollout" in msg["content"])
            self.assertEqual(displayed["unallocated_usd"], 15)
            return draft(answer(1, "The comparison distinguishes settled guardrail results.", "ab-test_01"),
                         answer(2, "Book a fictitious variant.", "ad_99999", facts=("fraud.9",)),
                         comparisons=("ab-test_01",))

        model = ScriptedModel(self.interpretation(context, "observed_comparison", "rollout_guardrail"),
                              call(2, ToolName.COMPARISONS), response)
        result = CaseAgent(evidence, model, optimizer=BudgetOptimizer()).run(context)
        self.assertEqual(result.status, Completion.STAGE4_VALIDATED, result.error)
        self.assertEqual(result.decision.allocations, result.rollout.allocations)
        self.assertEqual(result.decision.unallocated_budget_usd, Decimal(15))
        self.assertEqual({row.amount_usd for row in result.decision.allocations}, {Decimal(55), Decimal(110)})
        self.assertEqual([row["comparison_id"] for row in result.decision.comparisons], ["ab-test_01"])
        self.assertIn("future experiment", result.decision.rationale.lower())
        self.assertNotIn("fictitious", result.decision.rationale)
        self.assertNotIn("ad_99999", result.to_json())
        verification = [event for event in result.events if event["type"] == "optimizer"]
        run, = verification
        self.assertTrue(run["verified"])
        self.assertEqual(run["rollout_on"], context.request.as_of)
        self.assertEqual([event["name"] for event in result.events if event.get("origin") == "model"], ["get_comparisons"])
        fresh = EvidenceTools(self.dataset, self.reader, evidence.registry)
        verify_replay((item.to_json() for item in result.evidence_trace), fresh,
                      authorized_rollouts={context.request.case_id: context.request.as_of})

    def test_portfolio_projected_rows_local_market_and_tomorrow(self):
        evidence, context, _ = self.bound("case_442")
        model = ScriptedModel(self.interpretation(context, "overlapping_fixed_options"),
                              draft(answer(1, "Portfolio checked.", status="unsupported")))
        result = CaseAgent(evidence, model, optimizer=BudgetOptimizer()).run(context)
        self.assertEqual(result.status, Completion.STAGE4_VALIDATED, result.error)
        event = next(e for e in result.events if e["type"] == "optimizer")
        self.assertEqual(event["rollout_on"], context.request.as_of + timedelta(days=1))
        self.assertEqual(result.decision.unallocated_budget_usd, Decimal(20))
        self.assertTrue(all(row["primary"]["status"] == "projected" for row in result.decision.decision_metrics))
        self.assertTrue(all(row["secondary"]["limit"] == Decimal(12) for row in result.decision.decision_metrics))
        self.assertIn("15.00%", result.decision.rationale)
        self.assertIn("2/30 reviewed events", result.decision.rationale)

    def test_tolerance_uses_the_highest_volume_eligible_cohort_before_the_guardrail(self):
        evidence, context, _ = self.bound("case_03", InputMode.SAMPLE)
        model = ScriptedModel(self.interpretation(context, "sensitivity"),
                              draft(answer(1, "The selected ad is the leader.", status="unsupported")))
        result = CaseAgent(evidence, model, optimizer=BudgetOptimizer()).run(context)
        self.assertEqual(result.status, Completion.STAGE4_VALIDATED, result.error)
        self.assertIn("was ad_08 with 19 qualifying outcomes", result.decision.rationale)
        self.assertIn("4/23 reviewed events", result.decision.rationale)
        self.assertIn("at most 1 event", result.decision.rationale)
        self.assertNotIn("selected ad is the leader", result.decision.rationale)

    def test_rejects_a_draft_with_allocation_fields(self):
        evidence, context, _ = self.bound("case_03", InputMode.SAMPLE)
        model = ScriptedModel(self.interpretation(context, "rollout_guardrail"), finish(
            answers=(answer(1, "Candidate cleared.", status="unsupported"),),
            decision_metrics=[], excluded_candidates=[], analyzed_comparisons=[], copy_recommendations=[],
            allocations=[{"scope_id": "scope_76", "ad_id": "ad_08", "amount_usd": 185}],
        ))
        result = CaseAgent(evidence, model, optimizer=BudgetOptimizer(), limits=Limits(corrections=0)).run(context)
        self.assertEqual(result.status, Completion.FAILED)
        self.assertEqual(result.error, "decision_correction_limit")
        self.assertIsNone(result.decision)
        self.assertEqual(result.rollout.allocations[0].placement.ad_id, "ad_06")

    def test_invalid_optimizer_result_is_cleared_by_the_independent_verifier(self):
        _, context, binding = self.bound("case_59")

        class Tampered:
            def optimize(self, inputs):
                record = BudgetOptimizer().optimize(inputs)
                return replace(record, allocations=(Allocation(Placement("scope_340", "ad_102"), Decimal(999)),))

        execution = execute_rollout(binding, Tampered())
        self.assertFalse(execution.verified)
        self.assertIn("allocations_disagree_with_selections", execution.violations)
        self.assertEqual(execution.result.allocations, ())
        self.assertEqual(execution.result.unallocated_usd, context.budget_usd)
        self.assertIsNone(execution.experiment_input())
        self.assertIsNotNone(execution.trace()["rejected_result_digest"])

    def test_scoped_request_budget_and_exact_text_clearance(self):
        for case_id, ad in (("case_38", "ad_67"), ("case_326", "ad_61"), ("case_599", "ad_58")):
            with self.subTest(id=case_id):
                _, context, bound = self.bound(case_id)
                execution = execute_rollout(bound, BudgetOptimizer())
                allocation, = execution.result.allocations
                self.assertEqual(allocation.placement.ad_id, ad)
                self.assertEqual(allocation.amount_usd, context.budget_usd)
                self.assertTrue(execution.verified)
        for case_id in ("case_548", "case_554"):
            with self.subTest(id=case_id):
                _, context, bound = self.bound(case_id)
                execution = execute_rollout(bound, BudgetOptimizer())
                self.assertTrue(execution.verified)
                allocation, = execution.result.allocations
                self.assertEqual(allocation.amount_usd, context.budget_usd)

    def test_signed_crop_full_frame_and_asset_hash_controls(self):
        evidence, _, allowed = self.bound("case_638")
        allowed_result = execute_rollout(allowed, BudgetOptimizer())
        self.assertTrue(allowed_result.result.allocations)
        self.assertIn("Approved top 76% crop", allowed_result.rationale())
        self.assertTrue(any(ref.source == "media" for ref in allowed_result.sources()))
        _, _, locked = self.bound("case_639")
        self.assertFalse(execute_rollout(locked, BudgetOptimizer()).result.allocations)
        # Missing verified intrinsic source evidence cannot clear the crop.
        evidence.media._profiles = {}
        self.assertFalse(execute_rollout(allowed, BudgetOptimizer()).result.allocations)

    def test_stage_five_gets_residual_and_quotes_only_for_verified_rollout(self):
        _, _, bound = self.bound("case_637", InputMode.SAMPLE)
        result = execute_rollout(bound, BudgetOptimizer())
        handoff = result.experiment_input()
        self.assertEqual(handoff.rollout.unallocated_usd, Decimal(30))
        self.assertTrue(handoff.constraints.testing_quotes)
        self.assertIsNone(handoff.comparison)
