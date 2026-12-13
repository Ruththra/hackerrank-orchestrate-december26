from decimal import Decimal
import re
from time import monotonic
import unittest
from urllib.error import HTTPError

from agent.evidence import Dataset, open_evidence
from agent.model_tools import tool_definitions
from agent.provider import (
    DEFAULT_FIREWORKS_MODEL, FIREWORKS_GLM_MODEL, FIREWORKS_GPT_OSS_MODEL, FireworksModel, ModelError, ProviderConfig, TokenUsage,
    parse_json,
)
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Completion, Limits
from agent.synthesis import DRAFT_SCHEMA, FIREWORKS_SUMMARY_PATTERN, _NUMBER_WORDS
from agent.tools import EvidenceTools, ToolName

from test_stage3 import RELEASE, ScriptedModel, answer, call, draft, finish


class FireworksTests(unittest.TestCase):
    env = {"FIREWORKS_API_KEY": "fireworks-test-credential", "ORCHESTRATE_PROVIDER": "fireworks"}

    def complete(self, model, attempts, tools):
        return model.complete([{"role": "developer", "content": "Synthetic fixture."}], tools, DRAFT_SCHEMA,
                              deadline=monotonic() + 10, max_output_tokens=128, max_input_tokens=30000,
                              max_attempts=3, on_attempt=attempts.append)

    def test_wire_payload_and_billed_usage(self):
        def send(request, _):
            self.assertEqual(request.full_url, "https://api.fireworks.ai/inference/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + self.env["FIREWORKS_API_KEY"])
            payload = parse_json(request.data.decode())
            self.assertEqual(payload["model"], FIREWORKS_GLM_MODEL)
            self.assertEqual(payload["context_length_exceeded_behavior"], "error")
            self.assertFalse(payload["parallel_tool_calls"])
            self.assertEqual(payload["service_tier"], "default")
            self.assertEqual(payload["reasoning_effort"], 64)
            self.assertEqual(payload["response_format"]["json_schema"]["schema"], DRAFT_SCHEMA)
            self.assertNotIn("store", payload)
            return exact_json({
                "id": "chatcmpl-test",
                "model": FIREWORKS_GLM_MODEL,
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                          "prompt_tokens_details": {"cached_tokens": 25},
                          "completion_tokens_details": {"reasoning_tokens": 10}},
                "choices": [{"finish_reason": "stop", "message": {"content": "{}", "reasoning_content": "private"}}],
            }).encode(), "request-test"

        attempts = []
        self.assertEqual(ProviderConfig.from_env(self.env).model, DEFAULT_FIREWORKS_MODEL)
        model = FireworksModel(ProviderConfig("fireworks", FIREWORKS_GLM_MODEL, None), env=self.env, send=send)
        turn = self.complete(model, attempts, tool_definitions(interpreted=True))
        self.assertEqual(turn.content, "{}")
        self.assertNotIn("private", repr(turn))
        attempt, = attempts
        self.assertEqual(attempt.usage.thinking_tokens, 10)
        self.assertEqual(attempt.usage.total_tokens, 120)
        self.assertEqual(attempt.usage.estimated_cost(attempt.model), Decimal("0.000022"))

    def test_cost_limit_enforced_before_calls_and_retries(self):
        attempts, requests = [], []

        def send(request, _):
            requests.append(request)
            raise HTTPError(request.full_url, 429, "", {"Retry-After": "1"}, None)

        config = ProviderConfig.from_env({**self.env, "ORCHESTRATE_MODEL": FIREWORKS_GPT_OSS_MODEL})
        payload = FireworksModel(config, env=self.env)._payload(
            [{"role": "developer", "content": "Synthetic fixture."}], [], DRAFT_SCHEMA, 128,
        )
        limit = TokenUsage(len(exact_json(payload)) + 512, 128, None).estimated_cost(config.model)
        once = FireworksModel(config, env=self.env, send=send, wait=lambda _: None, max_estimated_cost_usd=limit)
        with self.assertRaisesRegex(ModelError, "^estimated_cost_limit$"):
            self.complete(once, attempts, [])
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].error, "http_429")
        self.assertEqual(once.reserved_cost_usd, limit)

    def test_cost_limit_rejects_unpriced_model(self):
        with self.assertRaisesRegex(ModelError, "invalid_fireworks_cost_limit"):
            FireworksModel(ProviderConfig("fireworks", "accounts/fireworks/models/unpriced"),
                           env=self.env, max_estimated_cost_usd=Decimal("2"))

    def test_synthesis_reserves_turns_after_evidence(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset, mode=InputMode.SAMPLE)
        context = registry.case("case_01")
        question = context.request.question.split(". ")[0]
        script = ScriptedModel(
            call(1, "interpret_request", requirements=[{"topic": "rollout_guardrail", "question": question}]),
            call(2, ToolName.REQUEST),
            draft(answer(1, "Rollout feasibility is deferred.", status="requires_stage4"),
                  metrics=[{"scope_id": "scope_110", "ad_id": "ad_12"}]),
        )
        script.provider = "fireworks"
        with open_evidence(dataset) as reader:
            result = CaseAgent(EvidenceTools(dataset, reader, registry), script,
                               limits=Limits(model_calls=4, corrections=1)).run(context)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        self.assertTrue(script.received[1][1])
        self.assertEqual(script.received[2][1], [])
        properties = script.received[2][2]["properties"]
        self.assertEqual(properties["answers"]["minItems"], 1)
        self.assertEqual(properties["answers"]["maxItems"], 1)
        self.assertIn("secondary-report_04",
                      properties["answers"]["items"]["properties"]["source_ids"]["items"]["enum"])
        self.assertEqual(properties["analyzed_comparisons"]["maxItems"], 0)
        exclusions = properties["excluded_candidates"]["items"]["oneOf"]
        self.assertTrue(any(item["properties"]["reason"]["enum"] == ("guardrail_failed",) for item in exclusions))
        self.assertTrue(any(event["type"] == "synthesis_requested" for event in result.events))

    def test_native_summary_pattern_excludes_numeric_words(self):
        pattern = re.compile(FIREWORKS_SUMMARY_PATTERN)
        self.assertTrue(pattern.fullmatch("The first eligible cohort met its guardrail."))
        self.assertTrue(pattern.fullmatch("The neighborhood review settled."))
        for word in _NUMBER_WORDS:
            self.assertIsNone(pattern.fullmatch(f"The observed cohort had {word.upper()} losses."))
        self.assertIsNone(pattern.fullmatch("The cohort had 4 losses."))

    def test_summary_correction_keeps_the_validated_decision_fields(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset, mode=InputMode.SAMPLE)
        context = registry.case("case_01")
        question = context.request.question.split(". ")[0]
        before = draft(answer(1, "Stage four handles booking.", status="requires_stage4"),
                       metrics=[{"scope_id": "scope_110", "ad_id": "ad_12"}])
        script = ScriptedModel(
            call(1, "interpret_request", requirements=[{"topic": "rollout_guardrail", "question": question}]),
            before,
            finish(summary="The optimizer handles booking."),
        )
        script.provider = "fireworks"
        with open_evidence(dataset) as reader:
            result = CaseAgent(EvidenceTools(dataset, reader, registry), script).run(context)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        self.assertEqual(result.draft.answers[0].summary, "The optimizer handles booking.")
        self.assertEqual(result.draft.metrics[0].ad_id, "ad_12")
        messages, tools, schema = script.received[-1]
        self.assertEqual(schema["required"], ["summary"])
        self.assertEqual(len(messages), 2)
        self.assertEqual(tools, [])

    def test_tolerance_rejects_same_bound_from_wrong_cohort(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset, mode=InputMode.SAMPLE)
        context = registry.case("case_03")
        question = "Work out the largest number of late orders that its reviewed cohort could tolerate under the limit."

        def from_metrics(messages):
            payload = parse_json(messages[-1]["content"])
            chosen = payload["items"][0]
            return draft(
                answer(1, "The cited cohort determines the tolerance.", chosen["ad_id"],
                       facts=[f"{payload['result_ref']}.items.0.fixed_denominator_event_boundary"]),
                metrics=[{"scope_id": chosen["scope_id"], "ad_id": chosen["ad_id"]}],
            )

        script = ScriptedModel(
            call(1, "interpret_request", requirements=[{"topic": "sensitivity", "question": question}]),
            call(2, ToolName.METRICS, scope_id="scope_76", limit=5),
            from_metrics,
        )
        script.provider = "fireworks"
        with open_evidence(dataset) as reader:
            result = CaseAgent(EvidenceTools(dataset, reader, registry), script,
                               limits=Limits(corrections=0, context_bytes=135000, preview_bytes=32000)).run(context)
        self.assertEqual(result.error, "decision_correction_limit")
        self.assertTrue(any("cohort with most confirmed outcomes" in event.get("fields", {}).get("answers", "")
                            for event in result.events if event["type"] == "validation"))

    def test_prefetches_cross_market_order_for_explicit_net_media_request(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset, mode=InputMode.SAMPLE)
        context = registry.case("case_12")
        question = "Give the buyer the order in which to reserve the eligible Northeast and Midwest inventory."

        def synthesize(messages):
            order = parse_json(messages[-1]["content"])["verified_net_media_market_order"]
            self.assertEqual([(row["market"], row["ad_id"], row["net_per_media_dollar"]) for row in order],
                             [("Midwest", "ad_53", Decimal("5.39")), ("Northeast", "ad_53", Decimal("4.70"))])
            return draft(
                answer(1, "The Midwest precedes the Northeast. Booking awaits the optimizer.", status="requires_stage4"),
                metrics=[{"scope_id": row["scope_id"], "ad_id": row["ad_id"]} for row in order],
            )

        script = ScriptedModel(
            call(1, "interpret_request", requirements=[{"topic": "rollout_guardrail", "question": question}]),
            synthesize,
        )
        script.provider = "fireworks"
        with open_evidence(dataset) as reader:
            result = CaseAgent(EvidenceTools(dataset, reader, registry), script,
                               limits=Limits(context_bytes=120000, preview_bytes=32000)).run(context)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        self.assertIn("Midwest ad_53 at $5.39 net per media dollar, then Northeast ad_53 at $4.70",
                      result.decision.rationale)
