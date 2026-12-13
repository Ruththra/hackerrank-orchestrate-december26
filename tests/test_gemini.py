"""Provider wire and case-loop tests using documented Gemini REST shapes."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.error import HTTPError
import json
import unittest

from agent.config import load_environment
from agent.evidence import Dataset, open_evidence
from agent.gemini import GeminiModel
from agent.model_tools import INTERPRET, object_schema
from agent.provider import DEFAULT_GEMINI_MODEL, DEFAULT_MODEL, ModelError, ProviderConfig, parse_json
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Completion, Limits
from agent.synthesis import DRAFT_SCHEMA
from agent.tools import EvidenceTools
from test_relational import RELEASE


_KEY = "fixture-only-gemini-credential"
_ENV = {"GEMINI_API_KEY": _KEY}
_SIGNATURE = "c2lnbmVkLXRlc3QtYnl0ZXM="


def response(*parts, reason="STOP", index=0, usage=True):
    data = {
        "modelVersion": DEFAULT_GEMINI_MODEL, "responseId": f"gemini-test-{index}",
        "candidates": [{"content": {"role": "model", "parts": list(parts)}, "finishReason": reason}],
    }
    if usage:
        data["usageMetadata"] = {"promptTokenCount": 100, "candidatesTokenCount": 30,
                                 "cachedContentTokenCount": 20, "thoughtsTokenCount": 3,
                                 "toolUsePromptTokenCount": 5, "totalTokenCount": 138}
    return json.dumps(data).encode()


def function(name, args, *, signature=None, identifier=None):
    part = {"functionCall": {"name": name, "args": args}}
    if signature:
        part["thoughtSignature"] = signature
    if identifier:
        part["functionCall"]["id"] = identifier
    return part


class EnvironmentTests(unittest.TestCase):
    def test_literals_and_process_precedence(self):
        with TemporaryDirectory() as scratch:
            envfile = Path(scratch) / ".env"
            envfile.write_text("GEMINI_API_KEY='fixture # literal'\nexport ORCHESTRATE_PROVIDER=gemini # model\n"
                               "ORCHESTRATE_MODEL=\n", encoding="utf-8")
            env = load_environment({"GEMINI_API_KEY": "override"}, path=envfile)
            self.assertEqual(env["GEMINI_API_KEY"], "override")
            self.assertEqual(ProviderConfig.from_env(env).model, DEFAULT_GEMINI_MODEL)
            self.assertEqual(ProviderConfig.from_env({}).model, DEFAULT_MODEL)

    def test_malformed_and_symlink_config_are_safe(self):
        with TemporaryDirectory() as scratch:
            file = Path(scratch) / "config"
            file.write_text('GEMINI_API_KEY="fixture-secret\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"line 1$") as error:
                load_environment({}, path=file)
            self.assertNotIn("fixture-secret", str(error.exception))
            link = file.parent / ".env"
            link.symlink_to(file)
            with self.assertRaisesRegex(ValueError, "Cannot open"):
                load_environment({}, path=link)
            file.write_text("KEY=first\nKEY=second\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                load_environment({}, path=file)

    def test_default_location_is_independent_of_cwd(self):
        from agent.config import _PROJECT_ENV
        self.assertEqual(_PROJECT_ENV, RELEASE.parent / ".env")

    def test_provider_configuration(self):
        self.assertEqual(ProviderConfig.from_env({"ORCHESTRATE_PROVIDER": "gemini",
                         "ORCHESTRATE_MODEL": "gemini-3.6-flash"}).model, "gemini-3.6-flash")
        with self.assertRaises(ValueError):
            ProviderConfig("gemini", "gemini-3.8-flash", "minimal")
        with self.assertRaisesRegex(ModelError, "missing_gemini_api_key"):
            GeminiModel(ProviderConfig.from_env({"ORCHESTRATE_PROVIDER": "gemini"}), env={})
        with self.assertRaisesRegex(ValueError, "^Invalid provider limits$"):
            ProviderConfig.from_env({"ORCHESTRATE_TIMEOUT_SECONDS": "fixture-secret"})


class GeminiTests(unittest.TestCase):
    def setUp(self):
        self.config = ProviderConfig.from_env({"ORCHESTRATE_PROVIDER": "gemini"})
        self.history = [{"role": "developer", "content": "Keep the test synthetic."},
                        {"role": "user", "content": "Fetch the synthetic fixture."}]

    def complete(self, model, attempts, *, messages=None, tools=(), schema=DRAFT_SCHEMA, **options):
        limits = {"deadline": monotonic() + 10, "max_output_tokens": 800, "max_input_tokens": 30000,
                  "max_attempts": 3, "on_attempt": attempts.append}
        limits.update(options)
        return model.complete(self.history if messages is None else messages, tools, schema, **limits)

    def test_native_schema_and_usage(self):
        schema = object_schema(result={"type": "string", "enum": ["available"]})

        def send(request, timeout):
            self.assertEqual(request.full_url,
                             "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent")
            self.assertEqual(request.get_header("X-goog-api-key"), _KEY)
            self.assertNotIn(_KEY, request.full_url)
            body = json.loads(request.data)
            self.assertEqual(body["systemInstruction"]["parts"], [{"text": "Keep the test synthetic."}])
            self.assertEqual(body["generationConfig"]["responseJsonSchema"], schema)
            self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
            self.assertEqual(body["generationConfig"]["thinkingConfig"],
                             {"includeThoughts": False, "thinkingLevel": "LOW"})
            return response({"text": '{"result":'}, {"text": '"available"}'}), "request-test"

        attempts = []
        model = GeminiModel(self.config, env=_ENV, send=send)
        result = self.complete(model, attempts, schema=schema)
        self.assertEqual(parse_json(result.content), {"result": "available"})
        attempt, = attempts
        self.assertEqual(attempt.request_id, "request-test")
        self.assertEqual(attempt.response_id, "gemini-test-0")
        self.assertEqual(attempt.usage.total_tokens, 138)
        self.assertEqual(attempt.usage.output_tokens, 30)
        self.assertEqual(attempt.usage.thinking_tokens, 3)
        self.assertEqual(attempt.usage.tool_input_tokens, 5)

    def test_runtime_replays_parallel_calls_and_signatures_with_grouped_responses(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset, mode=InputMode.SAMPLE)
        ctx = registry.case("case_01")
        request = ctx.request.question.split(". ")[0]
        calls = (
            function("get_comparisons", {"limit": 1}, identifier="native_1", signature=_SIGNATURE),
            function("get_selected_snapshots", {"limit": 1}),
        )
        payloads = []

        def send(request_obj, timeout):
            payload = json.loads(request_obj.data)
            payloads.append(payload)
            index = len(payloads)
            if index == 4:
                self.assertNotIn("tools", payload)
                self.assertEqual(payload["generationConfig"]["responseJsonSchema"]["required"], ["answers"])
                self.assertEqual(payload["contents"][-3]["parts"], list(calls))
                repair = json.loads(payload["contents"][-1]["parts"][0]["text"])
                self.assertEqual(set(repair["repair"]), {"answers"})
                comp = payload["contents"][-2]["parts"][0]["functionResponse"]["response"]["items"][0]["comparison_id"]
                return response({"text": json.dumps({
                    "answers": [{"requirement": 1, "status": "answered",
                                 "summary": "The comparison supports a descriptive interpretation.",
                                 "source_ids": [comp], "fact_paths": []}],
                })}, index=index), None
            declarations = payload["tools"][0]["functionDeclarations"]
            self.assertEqual(payload["toolConfig"]["functionCallingConfig"]["mode"], "ANY")
            if index == 1:
                self.assertEqual([row["name"] for row in declarations], [INTERPRET])
                self.assertFalse(declarations[0]["parametersJsonSchema"]["additionalProperties"])
                return response(function(INTERPRET, {"requirements": [
                    {"topic": "observed_comparison", "question": request},
                ]}, signature=_SIGNATURE), index=index), None
            self.assertEqual(declarations[-1]["parametersJsonSchema"], DRAFT_SCHEMA)
            self.assertEqual(payload["contents"][1]["parts"][0]["thoughtSignature"], _SIGNATURE)
            self.assertEqual(payload["contents"][2]["parts"][0]["functionResponse"]["name"], INTERPRET)
            if index == 2:
                return response(*calls, index=index), None
            self.assertEqual(payload["contents"][-2]["parts"], list(calls))
            first, second = [part["functionResponse"] for part in payload["contents"][-1]["parts"]]
            self.assertEqual(first["id"], "native_1")
            self.assertNotIn("id", second)
            self.assertEqual(second["name"], "get_selected_snapshots")
            comp = first["response"]["items"][0]["comparison_id"]
            pair = json.loads(payload["contents"][0]["parts"][0]["text"])["evidence"]["validate_guardrails"]["items"][0]
            return response(function("submit_stage3_decision", {
                "answers": [{"requirement": 1, "status": "answered",
                             "summary": "The comparison supports a descriptive interpretation.",
                             "source_ids": ["ab-test_999999"], "fact_paths": []}],
                "decision_metrics": [{key: pair[key] for key in ("scope_id", "ad_id")}],
                "excluded_candidates": [], "analyzed_comparisons": [comp], "copy_recommendations": [],
            }), index=index), None

        with open_evidence(dataset) as reader:
            result = CaseAgent(EvidenceTools(dataset, reader, registry),
                               GeminiModel(self.config, env=_ENV, send=send)).run(ctx)
        self.assertEqual(result.status, Completion.STAGE3_VALIDATED, result.error)
        self.assertEqual(result.usage.thinking_tokens, 12)
        self.assertEqual(result.usage.total_tokens, 552)
        self.assertEqual(result.tool_calls, 6)
        self.assertEqual(result.corrections, 1)
        self.assertEqual(len(result.decision.comparisons), 1)
        self.assertNotIn(_SIGNATURE, result.to_json())
        self.assertNotIn(_KEY, result.to_json())
        self.assertNotIn("ab-test_999999", result.to_json())

    def test_permanent_errors_malformed_data_refusal_and_redaction(self):
        def denied(request, _):
            raise HTTPError(request.full_url, 403, _KEY, {"x-request-id": _KEY}, None)

        for send, error in (
            (denied, "http_403"),
            (lambda *_: (b'{"results": }', None), "malformed_provider_response"),
            (lambda *_: (response(reason="SAFETY"), None), "provider_refusal"),
            (lambda *_: (response(reason="MAX_TOKENS"), None), "provider_output_limit"),
            (lambda *_: (response({"text": _KEY}), None), "provider_response_rejected"),
            (lambda *_: (response(function("get_request", [])), None), "malformed_provider_response"),
        ):
            with self.subTest(error=error):
                attempts = []
                model = GeminiModel(self.config, env=_ENV, send=send)
                with self.assertRaisesRegex(ModelError, f"^{error}$"):
                    self.complete(model, attempts)
                self.assertEqual(len(attempts), 1)
                self.assertNotIn(_KEY, repr(attempts))

    def test_retry_limits_budget_and_missing_usage(self):
        attempts, waits = [], []
        calls = iter([429, 503, 200])

        def send(request, _):
            code = next(calls)
            if code == 200:
                return response({"text": "{}"}, usage=False), None
            raise HTTPError(request.full_url, code, "", {"Retry-After": "1"}, None)

        model = GeminiModel(self.config, env=_ENV, send=send, wait=waits.append)
        self.assertEqual(self.complete(model, attempts).content, "{}")
        self.assertEqual(waits, [1, 2])
        self.assertIsNone(attempts[-1].usage)
        self.assertGreater(attempts[-1].unreported_token_allowance, 0)
        with self.assertRaisesRegex(ModelError, "input_token_allowance"):
            self.complete(model, [], max_input_tokens=1)
        with self.assertRaisesRegex(ModelError, "execution_deadline"):
            self.complete(model, [], deadline=0)

        single = GeminiModel(replace(self.config, retries=0), env=_ENV,
                             send=lambda request, _: self._raise_rate_limit(request))
        limited = []
        with self.assertRaisesRegex(ModelError, "http_429"):
            self.complete(single, limited)
        self.assertEqual(len(limited), 1)

    @staticmethod
    def _raise_rate_limit(request):
        raise HTTPError(request.full_url, 429, "", {}, None)

    def test_parallel_batch_cannot_overrun_case_tool_limit(self):
        dataset = Dataset(RELEASE)
        registry = load_cases(dataset, mode=InputMode.SAMPLE)
        ctx = registry.case("case_01")
        excerpt = ctx.request.question.split(". ")[0]
        responses = iter((
            response(function(INTERPRET, {"requirements": [
                {"topic": "observed_comparison", "question": excerpt},
            ]}, signature=_SIGNATURE), index=1),
            response(function("get_comparisons", {}), function("get_selected_snapshots", {}), index=2),
        ))
        model = GeminiModel(self.config, env=_ENV, send=lambda *_: (next(responses), None))
        with open_evidence(dataset) as reader:
            result = CaseAgent(EvidenceTools(dataset, reader, registry), model, limits=Limits(tool_calls=5)).run(ctx)
        self.assertEqual(result.error, "tool_call_limit")
        self.assertEqual(result.tool_calls, 4)
        self.assertEqual(len(result.evidence_trace), 3)
