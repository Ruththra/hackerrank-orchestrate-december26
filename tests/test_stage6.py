"""Stage 6 evaluator coverage with released data and scripted provider boundaries."""

from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agent.creative import LocalCreativeService
from agent.evidence import Dataset, open_evidence, release_identity
from agent.experiments import LocalExperimentService, result_deadline
from agent.optimizer import BudgetOptimizer
from agent.provider import parse_json
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Completion
from agent.stage5 import Stage5Services, TRIAL
from agent.tools import EvidenceTools

from evaluation.correction import evaluate_with_correction
from evaluation.evaluator import Evaluator
from evaluation.experiments import _released_quotes, _terms
from evaluation.main import main, read_traces
from evaluation.raw import RawCase, open_raw
from evaluation.reports import render_usage
from evaluation.schema import read_rows
from evaluation.stage6_acceptance import fixtures
from evaluation.semantic import SelectiveJudge

from test_stage3 import RELEASE, ScriptedModel, answer, call, draft, finish


class Stage6EvaluatorTests(TestCase):
    @classmethod
    def setUpClass(cls):
        sample = Dataset(RELEASE)
        cls.dataset = Dataset(RELEASE, release_identity(sample, sample=True))
        cls.registry = load_cases(cls.dataset, mode=InputMode.SAMPLE)
        cls.sample = read_rows(RELEASE / "sample_output.csv", {c.request.case_id for c in cls.registry})
        cls.reader = cls.enterClassContext(open_evidence(cls.dataset))
        cls.db = cls.enterClassContext(open_raw(cls.dataset))
        cls.evaluator = Evaluator(cls.db, cls.dataset, reader=cls.reader, registry=cls.registry)

    def evaluate(self, case, row=None, trace=None):
        return self.evaluator.evaluate(self.registry.case(case), row or self.sample[case], trace)

    def codes(self, verdict, severity="fail"):
        return {f.code for f in verdict.findings if f.severity == severity}

    def edited(self, case, field, update):
        row = dict(self.sample[case])
        data = parse_json(row[field])
        update(data)
        row[field] = exact_json(data)
        return row

    def agent_run(self, case="case_636", *, extra_tools=()):
        context = self.registry.case(case)
        model = ScriptedModel(
            call(1, "interpret_request", requirements=[
                {"topic": "priced_test", "question": context.request.question.split(". ")[0]}]),
            call(2, TRIAL),
            *extra_tools,
            draft(answer(1, "The signed trial options need separate evaluation.", status="requires_stage5")),
        )
        services = Stage5Services(LocalCreativeService(dataset=self.dataset), LocalExperimentService())
        result = CaseAgent(EvidenceTools(self.dataset, self.reader, self.registry), model,
                           optimizer=BudgetOptimizer(), stage5=services).run(context)
        self.assertEqual(result.status, Completion.STAGE5_VALIDATED, result.error)
        return result

    def test_worked_contract_and_raw_checks(self):
        verdicts = [self.evaluate(case) for case in self.sample]
        self.assertEqual(Counter(v.status for v in verdicts), {"REVIEW": 37})
        self.assertTrue(all("missing_agent_trace" in self.codes(v, "review") for v in verdicts))

    def test_runner_trace_replay_and_tampered_optimizer(self):
        result = self.agent_run()
        trace = parse_json(result.to_json())["run"]
        row = result.decision.csv_record()
        verdict = self.evaluate(result.case_id, row, trace)
        self.assertEqual(self.codes(verdict), set(), verdict.findings)
        self.assertNotIn("objective_optimality_unverified", self.codes(verdict, "review"))
        optimizer = next(event for event in trace["events"] if event.get("type") == "optimizer")
        optimizer["result_digest"] = "tampered"
        self.assertIn("trace_mismatch", self.codes(self.evaluate(result.case_id, row, trace)))

    def test_replay_preserves_multicase_trace_offsets_and_rejects_gaps(self):
        result = self.agent_run(extra_tools=(call(3, "get_constraints", limit=3),))
        trace = parse_json(result.to_json())["run"]
        row = result.decision.csv_record()
        self.assertGreater(len(trace["evidence_trace"]), 1)
        for call_trace in trace["evidence_trace"]:
            call_trace["call_id"] += 10
        self.assertEqual(self.codes(self.evaluate(result.case_id, row, trace)), set())
        trace["evidence_trace"][-1]["call_id"] += 1
        self.assertIn("trace_mismatch", self.codes(self.evaluate(result.case_id, row, trace)))

    def test_tampered_tool_digest_and_csv_are_detected(self):
        result = self.agent_run()
        row = result.decision.csv_record()
        trace = parse_json(result.to_json())["run"]
        trace["evidence_trace"][0]["result_sha256"] = "tampered"
        self.assertIn("trace_mismatch", self.codes(self.evaluate(result.case_id, row, trace)))
        trace = parse_json(result.to_json())["run"]
        self.assertIn("trace_mismatch", self.codes(self.evaluate(result.case_id, {**row, "rationale": "Changed."}, trace)))

    def test_unknown_source_and_wrong_guardrail(self):
        row = self.edited("case_01", "evidence_refs_json",
                          lambda rows: rows.append({"source_id": "secondary-report_999999", "detail": "invented"}))
        self.assertIn("source_not_visible", self.codes(self.evaluate("case_01", row)))
        row = self.edited("case_01", "decision_metrics_json",
                          lambda metrics: metrics[0]["secondary"].update({"limit": 100, "meets_limit": True}))
        self.assertIn("wrong_guardrail", self.codes(self.evaluate("case_01", row)))

    def test_released_future_report_never_visible(self):
        cutoff = self.registry.case("case_01").request.as_of.isoformat()
        future = self.db.execute("""SELECT r.report_id FROM secondary_reports.secondary_reports r
            JOIN delivery_report.delivery_report d USING(delivery_id)
            JOIN case_scopes.case_scopes s USING(scope_id)
            WHERE s.case_id=? AND r.reported_on>? ORDER BY r.report_id LIMIT 1""",
            ("case_01", cutoff)).fetchone()
        self.assertIsNotNone(future)
        row = self.edited("case_01", "evidence_refs_json",
                          lambda rows: rows.append({"source_id": future[0], "detail": "future claim"}))
        self.assertIn("source_not_visible", self.codes(self.evaluate("case_01", row)))

    def test_malformed_enum_bad_number_and_unknown_placement(self):
        for bad in (None, [], {}, 1, True):
            row = self.edited("case_01", "decision_metrics_json",
                              lambda metrics: metrics[0]["primary"].update({"status": bad, "unit": bad}))
            self.assertIn("invalid_metric", self.codes(self.evaluate("case_01", row)))
        row = self.edited("case_01", "allocations_json",
                          lambda allocations: allocations[0].update({"allocation_usd": True}))
        self.assertIn("invalid_funding_line", self.codes(self.evaluate("case_01", row)))
        row = self.edited("case_01", "allocations_json",
                          lambda allocations: allocations[0].update({"scope": {"scope_id": "scope_999999"}}))
        self.assertIn("ineligible_funding", self.codes(self.evaluate("case_01", row)))

    def test_comparison_binding_causal_and_trial_ledger(self):
        row = self.edited("case_01", "comparisons_json",
                          lambda comparisons: comparisons[0].update({"arms": ["arm_99", "arm_02"]}))
        self.assertIn("comparison_binding", self.codes(self.evaluate("case_01", row)))
        row = self.edited("case_32", "comparisons_json",
                          lambda comparisons: comparisons[0].update({"finding": "Cup count caused the win."}))
        self.assertIn("unsupported_causal_claim", self.codes(self.evaluate("case_32", row)))
        row = self.edited("case_636", "comparisons_json", lambda comparisons: comparisons[0].update(
            {"estimated_cost_usd": 25, "available_for_test_usd": 10, "fits_budget": False}))
        self.assertTrue({"trial_spent_rollout_budget", "trial_terms_not_reproduced"} <= self.codes(
            self.evaluate("case_636", row)))

    def test_wrong_creative_variant_and_irreconcilable_corruption(self):
        row = self.edited("case_01", "creative_recommendations_json", lambda items: items[0].update(
            {"ad_variant_id": "ad_999999"}))
        self.assertIn("unsupported_creative", self.codes(self.evaluate("case_01", row)))
        case = self.registry.case("case_01")
        result = evaluate_with_correction(self.evaluator, case, {**row, "unallocated_budget_usd": "12"}, repair=True)
        self.assertEqual(result.outcome, "unchanged")
        self.assertEqual(result.verdict.status, "FAIL")

    def test_one_exact_residual_correction_and_revalidation(self):
        row = {**self.sample["case_01"], "unallocated_budget_usd": "14"}
        corrected = evaluate_with_correction(self.evaluator, self.registry.case("case_01"), row, repair=True)
        self.assertEqual(corrected.original.status, "FAIL")
        self.assertEqual(corrected.outcome, "corrected_and_revalidated")
        self.assertEqual(Decimal(corrected.row["unallocated_budget_usd"]), Decimal(15))
        self.assertEqual(corrected.verdict.status, "REVIEW")
        self.assertEqual(row["unallocated_budget_usd"], "14")

    def test_semantic_selection_caching_authorization_and_hard_stop(self):
        model = ScriptedModel(finish(status="uncertain", reason="The cited video cue requires inspection.",
                                    source_id="", claim_excerpt="", source_excerpt=""))
        with self.assertRaises(ValueError):
            SelectiveJudge(model, max_calls=1)
        judge = SelectiveJudge(model, authorized=True, max_calls=1, max_context_bytes=15_000)
        evaluator = Evaluator(self.db, self.dataset, judge=judge)
        case = self.registry.case("case_01")
        row = self.sample["case_01"]
        evaluator.evaluate(case, {**row, "unallocated_budget_usd": "14"})
        self.assertEqual(judge.calls, 0)
        for _ in range(2):
            verdict = evaluator.evaluate(case, row)
            self.assertIn("semantic_review_pending", self.codes(verdict, "review"))
        self.assertEqual((judge.calls, judge.cache_hits, len(judge.attempts)), (1, 1, 1))

    def test_cli_and_usage_do_not_pass_offline_fixtures_as_live(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            status = main(["--dataset-root", str(RELEASE), "--mode", "sample", "--output-csv",
                           str(RELEASE / "sample_output.csv"), "--evaluation-dir", temp, "--offline-fixtures"])
            self.assertEqual(status, 1)
            self.assertEqual((directory / "evaluation.md").read_text().count("| case_"), 37)
            self.assertIn("Final run traces: 0", (directory / "usage_report.md").read_text())
            result = self.agent_run()
            path = directory / "trace.jsonl"
            path.write_text(result.to_json() + "\n", encoding="utf-8")
            traces = read_traces(path, {result.case_id})
            usage = render_usage(traces, cohort="scripted", total_cases=1)
            self.assertIn("435", usage)
            self.assertIn("Estimated total USD: unknown", usage)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(result.to_json() + "\n")
            with self.assertRaises(ValueError):
                read_traces(path, {result.case_id})

    def test_portfolio_and_review_deadline_against_raw_terms(self):
        registry = load_cases(self.dataset, mode=InputMode.SCORED)
        oversight = registry.case("case_426")
        raw = RawCase(self.db, self.dataset, oversight)
        deadline = result_deadline(oversight.request)
        self.assertEqual(deadline, date(2026, 12, 13))
        quote, = _released_quotes(raw)
        calculated, enrolled = _terms(quote, oversight.request, deadline, Decimal(46))
        self.assertEqual(calculated["estimated_cost_usd"], 46)
        self.assertEqual(calculated["settles_on"], "2026-12-14")
        self.assertFalse(calculated["fits_deadline"])
        self.assertTrue(enrolled)
        portfolio = registry.case("case_442")
        _, row, _ = next(fixtures(self.dataset, registry, self.reader, contexts=(portfolio,)))
        self.assertNotEqual(self.evaluator.evaluate(portfolio, row).status, "FAIL")
        metrics = parse_json(row["decision_metrics_json"])
        metrics[0]["secondary"]["value"] = 11
        bad = self.evaluator.evaluate(portfolio, {**row, "decision_metrics_json": exact_json(metrics)})
        self.assertIn("portfolio_projection_mismatch", self.codes(bad))

    def test_native_runner_integration_and_bounded_correction(self):
        from main import main as run_agent

        context = self.registry.case("case_636")
        good = ScriptedModel(
            call(1, "interpret_request", requirements=[
                {"topic": "priced_test", "question": context.request.question.split(". ")[0]}]),
            draft(answer(1, "The balance determines trial feasibility.", status="requires_stage5")),
        )
        self.assertEqual(len(good.received), 0)
        with TemporaryDirectory() as temp, patch("main.load_environment", return_value={}), patch(
            "main.OpenAIModel", return_value=good,
        ):
            root = Path(temp)
            status = run_agent(["--dataset-root", str(RELEASE), "--case-id", "case_636", "--output-csv",
                                str(root / "out.csv"), "--trace-jsonl", str(root / "out.jsonl"),
                                "--evaluation-dir", str(root / "evaluation")])
            self.assertEqual(status, 1)
            self.assertTrue((root / "out.csv").is_file())
            self.assertIn("| case_636 | REVIEW | REVIEW | PASS | REVIEW |",
                          (root / "evaluation" / "evaluation.md").read_text())
            self.assertIn("Final run traces: 1", (root / "evaluation" / "usage_report.md").read_text())

        result = self.agent_run()
        original = parse_json(result.to_json())["run"]
        row = result.decision.csv_record()
        attempts = []

        def replace_run(_, verdict):
            attempts.append(verdict)
            return row, original

        invalid = {**original, "release_id": "wrong"}
        fixed = evaluate_with_correction(self.evaluator, context, row, invalid, regenerate=replace_run)
        self.assertEqual((fixed.outcome, fixed.verdict.status, len(attempts)),
                         ("corrected_and_revalidated", "REVIEW", 1))
        rejected = evaluate_with_correction(self.evaluator, context, row, invalid,
                                            regenerate=lambda *_: (row, {**invalid, "release_id": "also-wrong"}))
        self.assertEqual((rejected.outcome, rejected.verdict.status), ("replacement_rejected", "FAIL"))

    def test_native_video_observation_is_bound_to_asset_and_measured_window(self):
        dataset = Dataset(RELEASE, release_identity(self.dataset, sample=False))
        registry = load_cases(dataset, mode=InputMode.SCORED)
        context = registry.case("case_249")
        model = ScriptedModel(
            call(1, "interpret_request", requirements=[
                {"topic": "creative_recommendation", "question": context.request.question.split(". ")[0]}]),
            call(2, "inspect_served_creative", delivery_id="delivery_1531", asset_order=1),
            draft(answer(1, "The observed opening supplies a creative cue.", status="requires_stage5")),
        )
        with open_evidence(dataset) as reader, open_raw(dataset) as db:
            result = CaseAgent(EvidenceTools(dataset, reader, registry), model, optimizer=BudgetOptimizer(),
                               stage5=Stage5Services(LocalCreativeService(dataset=dataset),
                                                     LocalExperimentService())).run(context)
            self.assertEqual(result.status, Completion.STAGE5_VALIDATED)
            evaluator = Evaluator(db, dataset, reader=reader, registry=registry)
            trace = parse_json(result.to_json())["run"]
            row = result.decision.csv_record()
            self.assertEqual(self.codes(evaluator.evaluate(context, row, trace)), set())
            media = next(e for e in trace["events"] if e.get("status") == "observed" and e.get("name") ==
                         "inspect_served_creative")
            original = media["preview"]["observations"][0]["original_timestamp_ms"]
            media["preview"]["observations"][0]["original_timestamp_ms"] = 99999
            self.assertIn("creative_observation_mismatch", self.codes(evaluator.evaluate(context, row, trace)))
            media["preview"]["observations"][0]["original_timestamp_ms"] = original
            for source in media["sources"]:
                if source["source"] == "media":
                    source["sha256"] = "tampered"
            self.assertIn("creative_observation_mismatch", self.codes(evaluator.evaluate(context, row, trace)))

    def test_market_specific_trial_keeps_its_rollout_and_uses_the_named_control(self):
        registry = load_cases(self.dataset, mode=InputMode.SCORED)
        for identifier, ad, cost in (("case_113", "ad_58", 48), ("case_121", "ad_92", 60),
                                     ("case_182", "ad_54", 60), ("case_352", "ad_28", 64),
                                     ("case_446", "ad_102", 54), ("case_592", "ad_75", 56),
                                     ("case_598", "ad_33", 56)):
            context = registry.case(identifier)
            _, row, _ = next(fixtures(self.dataset, registry, self.reader, contexts=(context,)))
            proposal, = [p for p in parse_json(row["comparisons_json"]) if p["status"] == "proposed"]
            self.assertIn(ad, proposal["arms"][0])
            self.assertEqual(proposal["estimated_cost_usd"], cost)
            self.assertTrue(proposal["fits_budget"])
            self.assertEqual(proposal["available_for_test_usd"], Decimal(row["unallocated_budget_usd"]))
            self.assertTrue(all(f.code != "trial_terms_not_reproduced" for f in self.evaluator.evaluate(
                context, row).findings))
