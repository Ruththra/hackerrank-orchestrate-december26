"""Regression tests for the native multimodal path and audited creative clearance."""

from dataclasses import replace
from decimal import Decimal
import json

from agent.creative import LocalCreativeService
from agent.creative_clearance import verify_creative_clearance
from agent.experiments import LocalExperimentService
from agent.optimizer import BudgetOptimizer
from agent.requests import InputMode, load_cases
from agent.rollout import execute_rollout, rollout_date
from agent.runtime import CaseAgent, Completion
from agent.stage5 import INSPECT, TRIAL, Stage5Services, apply_rollout
from agent.tools import EvidenceTools, ToolName

from test_stage3 import Dataset, ScriptedModel, RELEASE, answer, call, draft, open_evidence
from unittest import TestCase


class Stage5Integration(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = Dataset(RELEASE)
        cls.reader = cls.enterClassContext(open_evidence(cls.dataset))

    def setup_case(self, identifier, mode=InputMode.SCORED):
        registry = load_cases(self.dataset, mode=mode)
        evidence = EvidenceTools(self.dataset, self.reader, registry)
        return evidence, registry.case(identifier)

    def agent(self, evidence, model):
        return CaseAgent(evidence, model, optimizer=BudgetOptimizer(), stage5=Stage5Services(
            LocalCreativeService(dataset=self.dataset), LocalExperimentService()
        ))

    def test_live_tool_shape_dedup_and_unauthorized_arguments(self):
        evidence, context = self.setup_case("case_249")
        excerpt = context.request.question.split(". ")[0]
        model = ScriptedModel(
            call(1, "interpret_request", requirements=[{"topic": "creative_recommendation", "question": excerpt}]),
            call(2, INSPECT, delivery_id="delivery_1531", asset_order=1, case_id="other"),
            call(3, INSPECT, delivery_id="delivery_1531", asset_order=1),
            call(4, INSPECT, delivery_id="delivery_1531", asset_order=1),
            draft(answer(1, "The observed opening supplies a supported creative cue.", status="requires_stage5")),
        )
        result = self.agent(evidence, model).run(context)
        self.assertEqual(result.status, Completion.STAGE5_VALIDATED, result.error)
        events = [event for event in result.events if event.get("name") == INSPECT]
        self.assertEqual([event["status"] for event in events], ["rejected", "observed", "observed"])
        self.assertTrue(events[-1]["deduplicated"])
        self.assertTrue(all(0 <= o["original_timestamp_ms"] < 3900 for o in events[1]["preview"]["observations"]))
        self.assertEqual(result.decision.allocations[0].placement.ad_id, "ad_192")
        self.assertTrue(json.loads(result.decision.csv_record()["creative_recommendations_json"]))

    def test_signed_trial_native_preview_and_published_cost_do_not_spend_the_residual(self):
        evidence, context = self.setup_case("case_433")
        model = ScriptedModel(
            call(1, "interpret_request", requirements=[
                {"topic": "priced_test", "question": context.request.question.split(". ")[0]}]),
            call(2, TRIAL),
            draft(answer(1, "The signed trial options need separate evaluation.", status="requires_stage5")),
        )
        result = self.agent(evidence, model).run(context)
        self.assertEqual(result.status, Completion.STAGE5_VALIDATED, result.error)
        row, = result.decision.comparisons
        self.assertEqual((row["status"], row["comparison_id"]), ("proposed", None))
        self.assertEqual((row["estimated_cost_usd"], row["available_for_test_usd"]), (Decimal(22), Decimal(30)))
        self.assertEqual(row["settles_on"], "2026-02-25")
        self.assertTrue(row["fits_deadline"])
        self.assertEqual(result.decision.unallocated_budget_usd, Decimal(30))
        self.assertIn("ad-limit_698", {x["source_id"] for x in result.decision.evidence_refs})

    def test_gate_authorizes_exact_variant_and_preserves_full_artwork_hold(self):
        for identifier, variant in (("case_305", "ad_213"), ("case_249", "ad_192"), ("case_639", None)):
            evidence, context = self.setup_case(identifier)
            binding = evidence.bind(context, authorized_rollout_on=rollout_date(context))
            before = execute_rollout(binding, BudgetOptimizer())
            after = apply_rollout(binding, BudgetOptimizer())
            self.assertFalse(before.result.allocations)
            self.assertTrue(after.verified, after.violations)
            self.assertEqual([entry.placement.ad_id for entry in after.result.allocations], [variant] if variant else [])
            if variant:
                self.assertTrue(any(ref.source == "media" for ref in after.sources()))

    def test_published_window_cannot_be_replaced_by_a_different_variant(self):
        evidence, context = self.setup_case("case_249")
        binding = evidence.bind(context, authorized_rollout_on=rollout_date(context))
        approved = next(p for p in binding.constraint_packet().placements if p.ad_id == "ad_192")
        real_segments = binding.owned_segments
        binding.owned_segments = lambda delivery: tuple(
            replace(segment, asset=None) for segment in real_segments(delivery)
        )
        self.assertEqual(verify_creative_clearance(binding, approved), ())
        self.assertFalse(apply_rollout(binding, BudgetOptimizer()).result.allocations)

    def test_worked_quotes_preserve_both_exact_residuals(self):
        for identifier, residual, fits in (("case_636", Decimal(60), True), ("case_637", Decimal(30), False)):
            evidence, context = self.setup_case(identifier, InputMode.SAMPLE)
            model = ScriptedModel(
                call(1, "interpret_request", requirements=[
                    {"topic": "priced_test", "question": context.request.question.split(". ")[0]}]),
                draft(answer(1, "The current balance determines the experiment funding.", status="requires_stage5")),
            )
            result = self.agent(evidence, model).run(context)
            self.assertEqual(result.status, Completion.STAGE5_VALIDATED, result.error)
            trial, = result.decision.comparisons
            self.assertEqual((trial["estimated_cost_usd"], trial["available_for_test_usd"], trial["fits_budget"]),
                             (Decimal(50), residual, fits))
            self.assertNotIn("fits_deadline", trial)
            self.assertEqual(result.decision.unallocated_budget_usd, residual)

    def test_completed_comparison_keeps_arm_counts_and_causal_scope(self):
        evidence, context = self.setup_case("case_01", InputMode.SAMPLE)
        model = ScriptedModel(
            call(1, "interpret_request", requirements=[
                {"topic": "observed_comparison", "question": context.request.question.split(". ")[0]}]),
            call(2, ToolName.COMPARISONS),
            draft(answer(1, "The arms differ in qualifying results and review rates.", "ab-test_01"),
                  comparisons=("ab-test_01",)),
        )
        result = self.agent(evidence, model).run(context)
        self.assertEqual(result.status, Completion.STAGE5_VALIDATED, result.error)
        comparison, = (row for row in result.decision.comparisons if row["status"] == "analyzed")
        self.assertEqual(comparison["status"], "analyzed")
        self.assertIn("secondary numerator", comparison["finding"])
        self.assertIn("recorded arms", comparison["finding"])
