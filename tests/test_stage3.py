"""Stage 3 orchestration with release data and scripted model/HTTP boundaries."""

from contextlib import ExitStack
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
import json
import unittest

from agent.evidence import Dataset, open_evidence
from agent.model_tools import INTERPRET, tool_definitions
from agent.provider import DEFAULT_MODEL, ModelAttempt, ModelTurn, TokenUsage, ToolCall
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Completion, Limits
from agent.services import OptimizationInput
from agent.synthesis import CSV_HEADER
from agent.tools import EvidenceTools, ToolName
from agent.trace import verify_replay

from test_relational import RELEASE, source_rows


def call(index, name, **args):
    return ModelTurn(calls=(ToolCall(f"call_{index}", name, exact_json(args)),))


def finish(**fields):
    return ModelTurn(content=exact_json(fields))


def draft(*answers, metrics=(), comparisons=()):
    return finish(answers=answers, decision_metrics=metrics, analyzed_comparisons=comparisons,
                  excluded_candidates=[], copy_recommendations=[])


def answer(index, summary, *ids, status="answered", facts=()):
    return {"requirement": index, "summary": summary, "status": status, "source_ids": ids, "fact_paths": facts}


class ScriptedModel:
    provider = "mock"
    model = DEFAULT_MODEL

    def __init__(self, *turns):
        self.turns = iter(turns)
        self.received = []

    def complete(self, messages, tools, schema, **limits):
        self.received.append((list(messages), tools, schema))
        limits["on_attempt"](ModelAttempt(2, response_id=f"mock-{len(self.received)}", model=self.model,
                                          usage=TokenUsage(120, 25, 40)))
        turn = next(self.turns)
        return turn(messages) if callable(turn) else turn


class Stage3RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        cls.dataset = Dataset(RELEASE, "stage3-test-release")
        cls.registry = load_cases(cls.dataset, mode=InputMode.SAMPLE)
        cls.reader = resources.enter_context(open_evidence(cls.dataset))

    def setUp(self):
        self.evidence = EvidenceTools(self.dataset, self.reader, self.registry)
        self.context = self.registry.case("case_01")

    def interpretation(self, *topics, context=None):
        request = (context or self.context).request.question
        clauses = request.split(". ")
        return call(1, INTERPRET, requirements=[{"topic": topic, "question": clauses[index]}
                                               for index, topic in enumerate(topics)])

    def test_comparison_and_sensitivity_follow_distinct_model_selected_routes(self):
        def comparison_draft(messages):
            baseline = json.loads(messages[1]["content"])["evidence"]
            pair = baseline[ToolName.GUARDRAILS]["items"][0]
            comparison = json.loads(messages[-1]["content"])["items"][0]["comparison_id"]
            return draft(
                answer(1, "The completed comparison supplies both arm results.", comparison),
                answer(2, "The pending report leaves the associated guardrail unresolved.",
                       status="unsupported"),
                answer(3, "The opening requires inspection and a controlled design.", status="requires_stage5"),
                metrics=[{"scope_id": pair["scope_id"], "ad_id": pair["ad_id"]}],
                comparisons=[comparison],
            )

        model = ScriptedModel(self.interpretation("observed_comparison", "rollout_guardrail", "unpriced_test"),
                              call(2, ToolName.COMPARISONS), comparison_draft)
        first = CaseAgent(self.evidence, model).run(self.context)
        self.assertEqual(first.status, Completion.STAGE3_VALIDATED, first.error)
        self.assertEqual(len(first.draft.answers), 3)
        self.assertEqual(len(first.decision.comparisons[0]["arms"]), 2)
        self.assertIn("covered spend", first.decision.comparisons[0]["finding"])
        self.assertEqual(first.decision.unallocated_budget_usd, self.context.budget_usd)
        self.assertEqual(tuple(first.decision.csv_record()), CSV_HEADER)
        self.assertEqual(first.decision.allocations, ())
        self.assertEqual(first.usage.total_tokens, 435)
        self.assertEqual(first.usage.cached_input_tokens, 120)
        self.assertEqual(first.usage.estimated_cost_usd, Decimal("0.0005265"))
        self.assertEqual(first.tool_calls, 5)
        self.assertEqual(first.provider, "mock")
        self.assertEqual(json.loads(first.to_json())["run"]["events"][-1]["status"], "passed")
        self.assertEqual(model.received[0][1], tool_definitions(interpreted=False))
        self.assertIn(ToolName.COMPARISONS, [schema["function"]["name"] for schema in model.received[1][1]])
        fresh = EvidenceTools(self.dataset, self.reader, self.registry)
        verify_replay((item.to_json() for item in first.evidence_trace), fresh)

        ctx = self.registry.case("case_03")

        def sensitivity_draft(messages):
            metrics = json.loads(messages[-1]["content"])
            index, row = next((i, row) for i, row in enumerate(metrics["items"])
                              if row["fixed_denominator_event_boundary"] is not None)
            return draft(
                answer(1, "The exact secondary limit determines the event boundary.", row["ad_id"],
                       facts=[f"{metrics['result_ref']}.items.{index}.fixed_denominator_event_boundary"]),
                metrics=[{"scope_id": row["scope_id"], "ad_id": row["ad_id"]}],
            )

        second_model = ScriptedModel(self.interpretation("sensitivity", context=ctx), call(2, ToolName.METRICS),
                                     sensitivity_draft)
        second = CaseAgent(self.evidence, second_model).run(ctx)
        self.assertEqual(second.status, Completion.STAGE3_VALIDATED, second.error)
        for result, expected in ((first, ToolName.COMPARISONS), (second, ToolName.METRICS)):
            self.assertEqual([event["name"] for event in result.events if event.get("origin") == "model"], [expected])
        self.assertTrue(all(item.case.case_id == ctx.request.case_id for item in second.evidence_trace))

    def test_release_sample_baseline_and_immutable_context(self):
        for ctx in self.registry:
            with self.subTest(case=ctx.request.case_id):
                model = ScriptedModel(finish())
                run = CaseAgent(self.evidence, model, limits=Limits(corrections=0)).run(ctx)
                self.assertEqual(run.error, "decision_correction_limit")
                self.assertEqual(run.tool_calls, 3)
                baseline = json.loads(model.received[0][0][1]["content"])
                self.assertEqual(baseline["trusted_context"]["as_of"], ctx.request.as_of.isoformat())
                self.assertEqual(Decimal(str(baseline["trusted_context"]["budget_usd"])), ctx.budget_usd)
                self.assertEqual(baseline["trusted_context"]["qualifying_event"], ctx.request.success_event)
        with self.assertRaises(FrozenInstanceError):
            self.context.request.as_of = self.context.request.decision_deadline
        with self.assertRaises(ValueError):
            self.evidence.bind(replace(self.context))

    def test_funnel_is_cutoff_filtered_and_bound_to_owned_delivery(self):
        session = self.evidence.bind(self.context)
        deliveries = session.call(ToolName.OWNED).data.items
        delivery = deliveries[0].delivery.delivery_id
        result = session.call(ToolName.SNAPSHOTS, {"view": "funnel", "delivery_id": delivery})
        self.assertIsNone(result.error)
        expected = {}
        cutoff = self.context.request.as_of.isoformat()
        for row in source_rows("outcome_reports"):
            if row["delivery_id"] == delivery and row["reported_on"] <= cutoff:
                key = row["event"], row["stage"]
                if key not in expected or row["reported_on"] > expected[key]["reported_on"]:
                    expected[key] = row
        self.assertGreater(len(expected), 1)
        self.assertEqual({item.selected.report_id for item in result.data.items},
                         {row["report_id"] for row in expected.values()})
        other = self.evidence.bind(self.registry.case("case_02"))
        self.assertEqual(other.call(ToolName.SNAPSHOTS, {"view": "funnel", "delivery_id": delivery}).error.code,
                         "outside_case")

    def test_constraint_packet_supplies_optimizer_contract(self):
        horizon = self.context.request.as_of
        inputs = OptimizationInput(self.evidence.bind(self.context, authorized_rollout_on=horizon).constraint_packet())
        self.assertIs(inputs.constraints.context, self.context)
        self.assertEqual(inputs.constraints.rollout_on, horizon)
        self.assertEqual(inputs.constraints.remaining_budget_usd, self.context.budget_usd)
        self.assertTrue(any(item.historical and item.validation for item in inputs.constraints.placements))

    def test_rejects_injection_and_deduplicates_successful_reads(self):
        from agent.model_tools import invoke

        fixture = self.evidence.bind(self.context)
        first, _ = invoke(fixture, self.context, ToolName.REQUEST, {}, max_bytes=18000)
        source_id = first.sources[0].source_id
        model = ScriptedModel(
            self.interpretation("rollout_guardrail"),
            call(2, "execute_sql", query="SELECT * FROM unsafe"),
            call(3, ToolName.CONSTRAINTS, case_id="case_02", rollout_on="2099-01-01"),
            call(4, ToolName.OWNED, delivery_id="delivery_20"),
            call(5, ToolName.REQUEST),
            call(6, ToolName.REQUEST),
            draft(answer(1, "Funding awaits the deterministic optimization service.", source_id, status="requires_stage4"),
                  metrics=[{"scope_id": "scope_110", "ad_id": "ad_12"}]),
        )
        result = CaseAgent(self.evidence, model).run(self.context)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        rejected = [event for event in result.events if event.get("status") == "rejected"]
        self.assertEqual(len(rejected), 3)
        self.assertTrue(any(event.get("error", {}).get("code") == "outside_case" for event in rejected))
        reused = [event for event in result.events if event.get("status") == "reused"]
        self.assertEqual([event["result_ref"] for event in reused], ["r1", "r1"])
        self.assertEqual(len(result.evidence_trace), 4)
        trace = result.to_json()
        self.assertNotIn("SELECT *", trace)
        self.assertNotIn("2099-01-01", trace)
        self.assertIn("untrusted evidence", model.received[0][0][0]["content"])

    def test_targeted_repair_rejects_fabricated_citation_and_preserves_other_fields(self):
        plan = self.interpretation("rollout_guardrail")
        metrics = [{"scope_id": "scope_110", "ad_id": "ad_12"}]
        bad = draft(answer(1, "Fabricated number 900.", "secondary-report_999999"), metrics=metrics)
        patched = finish(answers=[answer(1, "The rollout requires optimization.", status="requires_stage4")])
        model = ScriptedModel(plan, bad, patched)
        result = CaseAgent(self.evidence, model).run(self.context)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        self.assertEqual(result.corrections, 1)
        _, tools, schema = model.received[-1]
        self.assertEqual(tools, [])
        self.assertEqual(schema["required"], ["answers"])
        self.assertEqual(len(result.decision.decision_metrics), 1)
        self.assertNotIn("secondary-report_999999", result.to_json())
        self.assertEqual([item["status"] for item in result.events if item["type"] == "validation"],
                         ["rejected", "passed"])

    def test_model_cannot_submit_financial_fields_or_omit_a_requirement(self):
        model = ScriptedModel(
            self.interpretation("rollout_guardrail", "aggregate_metrics"),
            finish(allocations_json=[{"allocation_usd": 180}]),
            draft(answer(1, "The rollout awaits optimization.", status="requires_stage4"),
                  metrics=[{"scope_id": "scope_110", "ad_id": "ad_12"}]),
        )
        result = CaseAgent(self.evidence, model, limits=Limits(corrections=1)).run(self.context)
        self.assertEqual(result.error, "decision_correction_limit")
        self.assertIsNone(result.decision)
        self.assertEqual(result.corrections, 1)
        self.assertTrue(any("answers" in event.get("fields", {}) for event in result.events
                            if event["type"] == "validation"))

    def test_limits_and_malformed_json_fail_closed(self):
        model = ScriptedModel(self.interpretation("rollout_guardrail"), ModelTurn(content='{"x":NaN}'))
        result = CaseAgent(self.evidence, model, limits=Limits(corrections=0)).run(self.context)
        self.assertEqual(result.error, "decision_correction_limit")
        self.assertIsNone(result.decision)
        for limits, expected in (
            (Limits(tool_calls=1), "tool_call_limit"),
            (Limits(context_bytes=1000), "context_byte_limit"),
            (Limits(total_tokens=100), "total_token_limit"),
            (Limits(duration_seconds=1e-9), "execution_deadline"),
            (Limits(model_calls=1), "model_call_limit"),
            (Limits(provider_attempts=1), "model_call_limit"),
        ):
            with self.subTest(expected=expected):
                result = CaseAgent(self.evidence, ScriptedModel(self.interpretation("rollout_guardrail")),
                                   limits=limits).run(self.context)
                self.assertEqual(result.error, expected)
                self.assertIsNone(result.decision)

    def test_pending_numbers_and_unrelated_source_cannot_be_promoted_to_facts(self):
        from agent.synthesis import Ledger, Preview
        from agent.provider import parse_json
        from agent.model_tools import invoke

        session = self.evidence.bind(self.context)
        result, raw = invoke(session, self.context, ToolName.SNAPSHOTS, {"limit": 6}, max_bytes=18000)
        ledger = Ledger()
        data = parse_json(raw)
        ledger.add("r1", Preview(result, data))
        found_pending = False
        for index, item in enumerate(data["items"]):
            secondary = item["secondary"]
            if secondary["availability"] != "observed" and secondary["selected"]:
                found_pending = True
                with self.assertRaisesRegex(ValueError, "unsettled"):
                    ledger.fact(f"r1.items.{index}.secondary.selected.numerator",
                                (secondary["selected"]["report_id"],))
        self.assertTrue(found_pending)
        first, last = data["items"][0], data["items"][-1]
        fact = ledger.fact("r1.items.0.outcome.selected.count", (first["outcome"]["selected"]["report_id"],))
        self.assertEqual(fact.value, first["outcome"]["selected"]["count"])
        with self.assertRaisesRegex(ValueError, "own placement or record"):
            ledger.fact("r1.items.0.outcome.selected.count", (last["delivery"]["delivery_id"],))

    def test_sample_projection_smoke_through_published_row(self):
        for ctx in self.registry:
            with self.subTest(case=ctx.request.case_id):
                def result_from_baseline(messages):
                    baseline = json.loads(messages[1]["content"])["evidence"]
                    placements = [{"scope_id": row["scope_id"], "ad_id": row["ad_id"]}
                                  for row in baseline[ToolName.GUARDRAILS]["items"]]
                    return draft(answer(1, "Budget optimization must verify a feasible rollout.", status="requires_stage4"),
                                 metrics=placements)

                model = ScriptedModel(self.interpretation("rollout_guardrail", context=ctx), result_from_baseline)
                result = CaseAgent(self.evidence, model).run(ctx)
                self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
                row = result.decision.csv_record()
                self.assertEqual(tuple(row), CSV_HEADER)
                for name, cell in row.items():
                    if name.endswith("_json"):
                        self.assertTrue(all(isinstance(item, dict) for item in json.loads(cell)))
                self.assertEqual(Decimal(row["unallocated_budget_usd"]), ctx.budget_usd)

    def test_copy_recommendation_requires_an_exact_catalog_reference(self):
        def synthesize(messages):
            creative = json.loads(messages[-1]["content"])
            return finish(
                answers=[answer(1, "Review the exact call to action.", creative["ad_id"])],
                decision_metrics=[{"scope_id": "scope_110", "ad_id": "ad_12"}],
                excluded_candidates=[], analyzed_comparisons=[],
                copy_recommendations=[{"ad_id": creative["ad_id"], "element": "cta",
                                       "reference": "Fabricated visual cue",
                                       "proposed_change": "Keep the published call to action."}],
            )

        def patch(messages):
            preview = json.loads(messages[-2]["content"])
            return finish(copy_recommendations=[{
                "ad_id": preview["ad_id"], "element": "cta", "reference": preview["cta"],
                "proposed_change": "Keep the published call to action.",
            }])

        model = ScriptedModel(self.interpretation("creative_recommendation"),
                              call(2, ToolName.CREATIVE, ad_id="ad_12"), synthesize, patch)
        result = CaseAgent(self.evidence, model).run(self.context)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        self.assertEqual(result.corrections, 1)
        self.assertEqual(result.decision.creative_recommendations[0]["element"], "cta")
        self.assertNotIn("Fabricated visual cue", result.to_json())


class ProviderTests(unittest.TestCase):
    def setUp(self):
        from agent.provider import OpenAIModel, ProviderConfig

        self.config = ProviderConfig
        self.adapter = OpenAIModel
        self.secret = "unit-test-credential"
        self.env = {"OPENAI_API_KEY": self.secret}

    def transport_turn(self, adapter, attempts, **options):
        from time import monotonic
        from agent.synthesis import DRAFT_SCHEMA

        defaults = {"deadline": monotonic() + 20, "max_output_tokens": 1500,
                    "max_input_tokens": 15000, "max_attempts": 3, "on_attempt": attempts.append}
        defaults.update(options)
        return adapter.complete([{"role": "developer", "content": "Test."}], [], DRAFT_SCHEMA, **defaults)

    def response(self, *, finish_reason="stop", message=None):
        return exact_json({
            "id": "completion_test", "model": DEFAULT_MODEL,
            "choices": [{"message": message or {"content": "{}"}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 180, "completion_tokens": 30,
                      "prompt_tokens_details": {"cached_tokens": 50}},
        }).encode()

    def test_config_credentials_and_request_envelope(self):
        from agent.provider import ModelError

        with self.assertRaisesRegex(ModelError, "missing_openai_api_key"):
            self.adapter(self.config(), env={})
        with self.assertRaises(ValueError):
            self.config(provider="unregistered")
        with self.assertRaises(ValueError):
            self.config(timeout_seconds=float("inf"))
        self.assertIsNone(self.config.from_env({"ORCHESTRATE_REASONING_EFFORT": ""}).reasoning_effort)

        def send(request, timeout):
            self.assertEqual(request.full_url, "https://api.openai.com/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), f"Bearer {self.secret}")
            self.assertLessEqual(timeout, 45)
            body = json.loads(request.data)
            self.assertEqual(body["model"], DEFAULT_MODEL)
            self.assertEqual(body["max_completion_tokens"], 1500)
            self.assertFalse(body["store"])
            self.assertTrue(body["response_format"]["json_schema"]["strict"])
            return self.response(), "req_test"

        model = self.adapter(self.config(), env=self.env, send=send)
        attempts = []
        result = self.transport_turn(model, attempts)
        self.assertEqual(result.content, "{}")
        self.assertEqual(attempts[0].response_id, "completion_test")
        self.assertEqual(attempts[0].request_id, "req_test")
        self.assertEqual(attempts[0].usage.total_tokens, 210)
        self.assertNotIn(self.secret, repr(attempts))

    def test_native_tool_frame_and_forced_interpretation(self):
        from time import monotonic
        from agent.synthesis import DRAFT_SCHEMA

        def send(request, timeout):
            body = json.loads(request.data)
            self.assertEqual(body["tool_choice"]["function"]["name"], INTERPRET)
            self.assertFalse(body["parallel_tool_calls"])
            self.assertTrue(body["tools"][0]["function"]["strict"])
            return self.response(finish_reason="tool_calls", message={"content": None, "tool_calls": [{
                "id": "call_native", "type": "function", "function": {"name": INTERPRET, "arguments": "{}"},
            }]}), None

        attempts = []
        model = self.adapter(self.config(), env=self.env, send=send)
        result = model.complete([], tool_definitions(interpreted=False), DRAFT_SCHEMA,
                                deadline=monotonic() + 10, max_input_tokens=10000, max_output_tokens=400,
                                max_attempts=1, on_attempt=attempts.append)
        self.assertEqual(result.calls, (ToolCall("call_native", INTERPRET, "{}"),))
        self.assertEqual(attempts[0].usage.cached_input_tokens, 50)

    def test_transient_rate_limit_and_timeout_retries_are_bounded(self):
        from urllib.error import HTTPError

        responses = iter([429, TimeoutError(), self.response()])
        waits = []

        def send(request, timeout):
            next_response = next(responses)
            if next_response == 429:
                raise HTTPError(request.full_url, 429, self.secret,
                                {"Retry-After": "3", "x-request-id": self.secret}, None)
            if isinstance(next_response, TimeoutError):
                raise next_response
            return next_response, None

        attempts = []
        model = self.adapter(self.config(), env=self.env, send=send, wait=waits.append)
        self.assertEqual(self.transport_turn(model, attempts).content, "{}")
        self.assertEqual(waits, [3, 2])
        self.assertEqual([item.retrying for item in attempts], [True, True, False])
        self.assertIsNone(attempts[0].request_id)
        self.assertEqual([item.error for item in attempts], ["http_429", "provider_transport_failure", None])

    def test_provider_refusal_usage_and_invalid_responses(self):
        from agent.provider import ModelError

        for raw, error, reports_usage in (
            (b'{"choices": [}', "malformed_provider_response", False),
            (self.response(message={"refusal": "Unavailable"}), "provider_refusal", True),
            (self.response(finish_reason="length"), "provider_output_limit", True),
            (self.response(message={"content": self.secret}), "provider_response_rejected", False),
        ):
            with self.subTest(error=error):
                attempts = []
                model = self.adapter(self.config(), env=self.env, send=lambda *args: (raw, None))
                with self.assertRaisesRegex(ModelError, error):
                    self.transport_turn(model, attempts)
                self.assertEqual(len(attempts), 1)
                self.assertEqual(attempts[0].usage is not None, reports_usage)
                self.assertNotIn(self.secret, repr(attempts))

    def test_preflight_budget_and_deadline_disallow_network_requests(self):
        from agent.provider import ModelError

        def send(*args):
            self.fail("The transport was called after the preflight rejected the request")

        model = self.adapter(self.config(), env=self.env, send=send)
        for options, error in (({"max_input_tokens": 100}, "input_token_allowance"),
                               ({"deadline": 0}, "execution_deadline")):
            with self.assertRaisesRegex(ModelError, error):
                self.transport_turn(model, [], **options)
