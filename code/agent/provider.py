"""Bounded model transport, the OpenAI adapter and the model interface."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
import math
import os
import re
from time import monotonic, sleep
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .provenance import exact_json

DEFAULT_MODEL = "gpt-5.4-mini-2026-03-17"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
FIREWORKS_GLM_MODEL = "accounts/fireworks/models/glm-5p3-flash"
FIREWORKS_GPT_OSS_MODEL = "accounts/fireworks/models/gpt-oss-120b"
FIREWORKS_DEEPSEEK_MODEL = "accounts/fireworks/models/deepseek-v4p1-flash-1017"
DEFAULT_FIREWORKS_MODEL = FIREWORKS_DEEPSEEK_MODEL
_ENDPOINT = "https://api.openai.com/v1/chat/completions"
_RESPONSE_BYTES = 1024 * 1024
_RATES = tuple(map(Decimal, ("0.75", "0.075", "4.50")))
_FIREWORKS_RATES = {
    FIREWORKS_GLM_MODEL: tuple(map(Decimal, ("0.15", "0.03", "0.50"))),
    FIREWORKS_GPT_OSS_MODEL: tuple(map(Decimal, ("0.15", "0.015", "0.60"))),
    FIREWORKS_DEEPSEEK_MODEL: tuple(map(Decimal, ("0.30", "0.006", "1.20"))),
}
_FIREWORKS_MODEL_ID = re.compile(r"accounts/[A-Za-z0-9_.-]+/models/[A-Za-z0-9_.-]+")


class ModelError(Exception):
    """Public error codes only. Remote error bodies and headers stay private."""


def parse_json(raw: str):
    def object_pairs(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON key")
        return obj

    def invalid_number(_):
        raise ValueError("nonfinite JSON number")

    return json.loads(raw, parse_float=Decimal, parse_constant=invalid_number, object_pairs_hook=object_pairs)


@dataclass(frozen=True)
class ProviderConfig:
    provider: str = "openai"
    model: str = DEFAULT_MODEL
    reasoning_effort: str | None = "low"
    timeout_seconds: float = 45
    retries: int = 2

    def __post_init__(self):
        pattern = _FIREWORKS_MODEL_ID if self.provider == "fireworks" else r"[A-Za-z0-9_.:-]{1,120}"
        if self.provider not in ("openai", "gemini", "fireworks") or not re.fullmatch(pattern, self.model):
            raise ValueError("Unsupported provider or invalid model name")
        if self.reasoning_effort not in (None, "none", "minimal", "low", "medium", "high", "xhigh"):
            raise ValueError("Invalid reasoning effort")
        if self.provider == "gemini" and (
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", self.model)
            or self.reasoning_effort not in (None, "low", "medium", "high")
        ):
            raise ValueError("Invalid Gemini model or thinking level")
        if (not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0
                or type(self.retries) is not int or not 0 <= self.retries <= 5):
            raise ValueError("Invalid provider limits")

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ):
        provider = env.get("ORCHESTRATE_PROVIDER", "openai")
        model = {"gemini": DEFAULT_GEMINI_MODEL, "fireworks": DEFAULT_FIREWORKS_MODEL}.get(provider, DEFAULT_MODEL)
        try:
            timeout = float(env.get("ORCHESTRATE_TIMEOUT_SECONDS", "45"))
            retries = int(env.get("ORCHESTRATE_RETRIES", "2"))
        except (TypeError, ValueError):
            raise ValueError("Invalid provider limits") from None
        effort = "" if provider == "fireworks" else "low"
        return cls(provider, env.get("ORCHESTRATE_MODEL") or model,
                   env.get("ORCHESTRATE_REASONING_EFFORT", effort) or None, timeout, retries)


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None
    thinking_tokens: int | None = None
    tool_input_tokens: int | None = None
    reported_total_tokens: int | None = None
    thinking_in_output: bool = False

    def __post_init__(self):
        counts = (self.input_tokens, self.output_tokens)
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError("Invalid usage counts")
        for count in (self.thinking_tokens, self.tool_input_tokens, self.reported_total_tokens):
            if count is not None and (type(count) is not int or count < 0):
                raise ValueError("Invalid usage counts")
        if self.thinking_in_output and (self.thinking_tokens or 0) > self.output_tokens:
            raise ValueError("Thinking tokens exceed reported output")
        if self.reported_total_tokens is not None and self.reported_total_tokens < self._subtotal():
            raise ValueError("Provider total is smaller than reported token categories")
        cached = self.cached_input_tokens
        if cached is not None and (type(cached) is not int or not 0 <= cached <= self.input_tokens):
            raise ValueError("Invalid cached usage")

    @property
    def total_tokens(self) -> int:
        if self.reported_total_tokens is not None:
            return self.reported_total_tokens
        return self._subtotal()

    def _subtotal(self) -> int:
        thinking = 0 if self.thinking_in_output else (self.thinking_tokens or 0)
        return self.input_tokens + self.output_tokens + thinking + (self.tool_input_tokens or 0)

    def estimated_cost(self, model: str) -> Decimal | None:
        rates = _RATES if model in (DEFAULT_MODEL, "gpt-5.4-mini") else _FIREWORKS_RATES.get(model)
        if rates is None:
            return None
        uncached_rate, cached_rate, output_rate = rates
        cached = self.cached_input_tokens or 0
        return ((self.input_tokens - cached) * uncached_rate + cached * cached_rate
                + self.output_tokens * output_rate) / 1_000_000


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str = field(repr=False)


@dataclass(frozen=True)
class ModelTurn:
    calls: tuple[ToolCall, ...] = ()
    content: str | None = field(default=None, repr=False)
    native_message: dict | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ModelAttempt:
    duration_ms: int
    error: str | None = None
    retrying: bool = False
    response_id: str | None = None
    request_id: str | None = None
    model: str | None = None
    usage: TokenUsage | None = None
    unreported_token_allowance: int | None = None


class Model(Protocol):
    provider: str
    model: str

    def complete(
        self, messages: Sequence[dict], tools: Sequence[dict], schema: dict, *,
        deadline: float, max_output_tokens: int, max_input_tokens: int, max_attempts: int,
        on_attempt: Callable[[ModelAttempt], None],
    ) -> ModelTurn: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _send(request: Request, timeout: float) -> tuple[bytes, str | None]:
    with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        return response.read(_RESPONSE_BYTES + 1), _response_request_id(response.headers)


def _response_request_id(headers) -> str | None:
    if headers:
        return headers.get("x-request-id") or headers.get("x-goog-request-id")
    return None


def _provider_id(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,150}", value) else None


def _retry_delay(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            return (date - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None


class _HTTPModel:
    key_variable: str

    def __init__(self, config: ProviderConfig, *, env: Mapping[str, str] = os.environ,
                 send: Callable = _send, wait: Callable = sleep):
        self.provider = config.provider
        self.model = config.model
        self._config = config
        self._key = env.get(self.key_variable, "").strip()
        if not self._key:
            raise ModelError(f"missing_{self.key_variable.lower()}")
        if self._key in self.model or not re.fullmatch(r"[!-~]+", self._key):
            raise ModelError("invalid_provider_configuration")
        self._send = send
        self._wait = wait

    def _generate(self, endpoint, headers, payload, *, deadline, max_output_tokens, max_input_tokens,
                  max_attempts, on_attempt):
        body = exact_json(payload).encode("ascii")
        # Conservative local allowance, including space for hidden protocol framing.
        if len(body) + 512 > max_input_tokens:
            raise ModelError("input_token_allowance")
        request = Request(endpoint, data=body, method="POST", headers={**headers, "Content-Type": "application/json"})
        attempt_budget = len(body) + 512 + max_output_tokens
        permitted = min(self._config.retries + 1, max_attempts,
                        (max_input_tokens + max_output_tokens) // attempt_budget)
        for attempt in range(permitted):
            started = monotonic()
            if started >= deadline:
                raise ModelError("execution_deadline")
            self._reserve_attempt(len(body) + 512, max_output_tokens)
            retry_after = None
            request_id = None
            try:
                raw, request_id = self._send(request, min(self._config.timeout_seconds, deadline - started))
            except HTTPError as exc:
                status = exc.code
                request_id = _response_request_id(exc.headers)
                error = f"http_{status}"
                retryable = status in (408, 429, 500, 502, 503, 504)
                try:
                    retry_after = _retry_delay(exc.headers.get("Retry-After")) if exc.headers else None
                finally:
                    exc.close()
            except (TimeoutError, URLError, HTTPException, OSError):
                error, retryable = "provider_transport_failure", True
            else:
                if isinstance(request_id, str) and self._key in request_id:
                    request_id = None
                return self._response(raw, request_id, started, on_attempt, attempt_budget)
            delay = min(8, 2 ** attempt)
            if retry_after is not None and math.isfinite(retry_after):
                delay = max(delay, retry_after)
            retry = retryable and attempt + 1 < permitted and monotonic() + delay < deadline
            if isinstance(request_id, str) and self._key in request_id:
                request_id = None
            on_attempt(ModelAttempt(round((monotonic() - started) * 1000), error, retry,
                                    request_id=_provider_id(request_id), unreported_token_allowance=attempt_budget))
            if not retry:
                raise ModelError(error)
            self._wait(delay)
        raise ModelError("model_attempt_limit")

    def _reserve_attempt(self, input_allowance: int, output_limit: int) -> None:
        """Providers may bound total estimated spend before a network attempt."""


class OpenAIModel(_HTTPModel):
    key_variable = "OPENAI_API_KEY"
    endpoint = _ENDPOINT

    def complete(self, messages, tools, schema, *, deadline, max_output_tokens, max_input_tokens,
                 max_attempts, on_attempt):
        payload = self._payload(messages, tools, schema, max_output_tokens)
        return self._generate(self.endpoint, {"Authorization": f"Bearer {self._key}"}, payload,
                              deadline=deadline, max_output_tokens=max_output_tokens,
                              max_input_tokens=max_input_tokens, max_attempts=max_attempts, on_attempt=on_attempt)

    def _payload(self, messages, tools, schema, max_output_tokens):
        payload = {
            "model": self.model, "messages": messages, "max_completion_tokens": max_output_tokens,
            "store": False,
        }
        if len(tools) == 1 and tools[0]["function"]["name"] == "interpret_request":
            payload["tool_choice"] = {"type": "function", "function": {"name": "interpret_request"}}
        else:
            payload["response_format"] = {
                "type": "json_schema", "json_schema": {"name": "case_decision", "strict": True, "schema": schema},
            }
        if tools:
            payload.update(tools=tools, parallel_tool_calls=False)
        if self._config.reasoning_effort is not None:
            payload["reasoning_effort"] = self._config.reasoning_effort
        return payload

    def _response_model(self, model) -> str | None:
        return _provider_id(model)

    def _usage(self, raw_usage) -> TokenUsage | None:
        return TokenUsage(raw_usage["prompt_tokens"], raw_usage["completion_tokens"],
                          (raw_usage.get("prompt_tokens_details") or {}).get("cached_tokens"))

    def _response(self, raw, request_id, started, on_attempt, attempt_budget) -> ModelTurn:
        response_id = actual_model = usage = error = turn = None
        try:
            if len(raw) > _RESPONSE_BYTES or self._key.encode() in raw:
                raise ModelError("provider_response_rejected")
            data = parse_json(raw.decode("utf-8"))
            if self._key in exact_json(data):
                raise ModelError("provider_response_rejected")
            response_id = _provider_id(data["id"])
            actual_model = self._response_model(data["model"])
            usage = self._usage(data["usage"])
            if not response_id or not actual_model or len(data["choices"]) != 1:
                raise ValueError("invalid response envelope")
            choice = data["choices"][0]
            message = choice["message"]
            reason = choice["finish_reason"]
            if message.get("refusal"):
                raise ModelError("provider_refusal")
            if reason == "tool_calls":
                calls = []
                for item in message["tool_calls"]:
                    function = item["function"]
                    call_id, name, args = item["id"], function["name"], function["arguments"]
                    if (item["type"] != "function" or not _provider_id(call_id)
                            or not _provider_id(name) or not isinstance(args, str)):
                        raise ValueError("invalid tool call")
                    calls.append(ToolCall(call_id, name, args))
                if not calls:
                    raise ValueError("missing calls")
                turn = ModelTurn(tuple(calls))
            elif reason == "stop" and isinstance(message.get("content"), str) and not message.get("tool_calls"):
                turn = ModelTurn(content=message["content"])
            elif reason == "length":
                raise ModelError("provider_output_limit")
            else:
                raise ModelError("provider_completion_unavailable")
        except ModelError as exc:
            error = str(exc)
        except (AttributeError, TypeError, KeyError, ValueError, RecursionError):
            error = "malformed_provider_response"
        on_attempt(ModelAttempt(round((monotonic() - started) * 1000), error, False, response_id,
                                _provider_id(request_id), actual_model, usage, None if usage else attempt_budget))
        if error:
            raise ModelError(error)
        return turn


class FireworksModel(OpenAIModel):
    key_variable = "FIREWORKS_API_KEY"
    endpoint = "https://api.fireworks.ai/inference/v1/chat/completions"

    def __init__(self, config: ProviderConfig, *, max_estimated_cost_usd: Decimal | None = None, **transport):
        super().__init__(config, **transport)
        if max_estimated_cost_usd is not None and (
            not max_estimated_cost_usd.is_finite() or max_estimated_cost_usd <= 0 or self.model not in _FIREWORKS_RATES
        ):
            raise ModelError("invalid_fireworks_cost_limit")
        self._max_estimated_cost_usd = max_estimated_cost_usd
        self.reserved_cost_usd = Decimal(0)

    def _reserve_attempt(self, input_allowance: int, output_limit: int) -> None:
        if self._max_estimated_cost_usd is None:
            return
        allowance = TokenUsage(input_allowance, output_limit, None).estimated_cost(self.model)
        next_cost = self.reserved_cost_usd + allowance
        if next_cost > self._max_estimated_cost_usd:
            raise ModelError("estimated_cost_limit")
        self.reserved_cost_usd = next_cost

    def _payload(self, messages, tools, schema, max_output_tokens):
        payload = super()._payload(messages, tools, schema, max_output_tokens)
        del payload["store"]  # Fireworks Chat Completions is stateless.
        payload.update(service_tier="default", context_length_exceeded_behavior="error")
        # GLM-5.3 requires thinking. Reserve the rest of the output for arguments or JSON.
        if self.model == FIREWORKS_GLM_MODEL and self._config.reasoning_effort is None:
            budget = 512 if "tool_choice" in payload else 1024
            payload["reasoning_effort"] = min(budget, max(1, max_output_tokens // 2))
        if self.model == FIREWORKS_DEEPSEEK_MODEL and self._config.reasoning_effort is None:
            payload["reasoning_effort"] = "none"
        if "tool_choice" in payload:
            instruction = (
                "Every question value must be copied verbatim from the case question, including its wording. "
                "Record different deliverables separately even when they occur in the same sentence. "
                "Use rollout_guardrail for booking, observed_comparison for a completed comparison, "
                "sensitivity for a maximum tolerable event count, and profitability for net value or return per dollar. "
                "If booking depends on a completed comparison, record both deliverables. "
                "Use observed_comparison only for an explicitly completed test or experiment. "
                "A sentence beginning with Count that defines the qualifying event is background. Omit that sentence."
            )
        else:
            instruction = "When answering, return a JSON object matching this schema: " + exact_json(schema)
            instruction += (
                "\nUse exactly one answer object per numbered requirement. Use arrays of strings for source_ids and "
                "fact_paths, with each citation listed at most once. Use empty arrays when appropriate."
                " Use market and variant labels in summaries. Keep identifiers, digits and number words "
                "such as one, two, three, and four out of summaries. "
                "List only retrieved completed comparisons and exclusions whose reason matches the retrieved verdict. "
                "If the request asks which markets to book first, state the order across markets by the requested "
                "metric and cite the winners in that order. Defer budget commitments while still reporting the ranking. "
                "When verified_net_media_market_order is available, use that ordered list as the source for ranking. "
                "For event tolerance, include the fixed_denominator_event_boundary fact. If the question names the "
                "cohort with most qualifying outcomes, choose the highest outcome count in the eligible market before "
                "applying the secondary guardrail. The booking candidate may be different."
            )
            if tools:
                instruction += (
                    "\nUse the baseline before reading more. When comparing multiple ads in one market, read guardrails "
                    "for its scope in a single page before reading detailed metrics. Never use an offset from an unfiltered "
                    "query with a new scope or ad filter. Read the applicable facts for the variant described by the "
                    "question, even if another variant passes a guardrail. "
                    "Use eligible_scope_metrics when it is provided, and only re-read it if pagination is required. "
                    "Read profitability or sensitivity metrics for the decision-relevant placements identified from "
                    "eligibility and guardrails. For each fact path, copy a citation from the same row's "
                    "verified_fact_source_ids. Use the fact paths provided by the metrics tool verbatim. "
                    "Skip unrelated investigations and return the draft once you can answer "
                    "or defer the interpreted requirements."
                )
        if messages and messages[0]["role"] in ("developer", "system"):
            first, *rest = messages
            payload["messages"] = [{**first, "content": first["content"] + "\n\n" + instruction}, *rest]
        else:
            payload["messages"] = [{"role": "developer", "content": instruction}, *messages]
        if "tool_choice" in payload:
            # Interpretation only needs the case and brief. Keep the full baseline for evidence selection.
            first_user = payload["messages"][1] if len(payload["messages"]) > 1 else {}
            if first_user.get("role") == "user":
                try:
                    baseline = parse_json(first_user["content"])
                except (TypeError, ValueError):
                    baseline = None
                if isinstance(baseline, dict) and {"trusted_context", "evidence"} <= baseline.keys():
                    baseline["evidence"] = {"get_request": baseline["evidence"]["get_request"]}
                    payload["messages"][1] = {**first_user, "content": exact_json(baseline)}
        return payload

    def _response_model(self, model) -> str | None:
        return model if isinstance(model, str) and _FIREWORKS_MODEL_ID.fullmatch(model) else None

    def _usage(self, raw_usage) -> TokenUsage | None:
        if raw_usage is None:
            return None
        return TokenUsage(
            raw_usage["prompt_tokens"], raw_usage["completion_tokens"],
            (raw_usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            thinking_tokens=(raw_usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            reported_total_tokens=raw_usage.get("total_tokens"), thinking_in_output=True,
        )
