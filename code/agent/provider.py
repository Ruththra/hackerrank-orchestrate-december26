"""Bounded OpenAI Chat Completions transport and an injectable model interface."""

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
_ENDPOINT = "https://api.openai.com/v1/chat/completions"
_RESPONSE_BYTES = 1024 * 1024
_RATES = tuple(map(Decimal, ("0.75", "0.075", "4.50")))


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
        if self.provider != "openai" or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", self.model):
            raise ValueError("Unsupported provider or invalid model name")
        if self.reasoning_effort not in (None, "none", "minimal", "low", "medium", "high", "xhigh"):
            raise ValueError("Invalid reasoning effort")
        if (not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0
                or type(self.retries) is not int or not 0 <= self.retries <= 5):
            raise ValueError("Invalid provider limits")

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ):
        return cls(
            env.get("ORCHESTRATE_PROVIDER", "openai"), env.get("ORCHESTRATE_MODEL", DEFAULT_MODEL),
            env.get("ORCHESTRATE_REASONING_EFFORT", "low") or None,
            float(env.get("ORCHESTRATE_TIMEOUT_SECONDS", "45")), int(env.get("ORCHESTRATE_RETRIES", "2")),
        )


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None

    def __post_init__(self):
        counts = (self.input_tokens, self.output_tokens)
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError("Invalid usage counts")
        cached = self.cached_input_tokens
        if cached is not None and (type(cached) is not int or not 0 <= cached <= self.input_tokens):
            raise ValueError("Invalid cached usage")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def estimated_cost(self, model: str) -> Decimal | None:
        if model not in (DEFAULT_MODEL, "gpt-5.4-mini"):
            return None
        uncached_rate, cached_rate, output_rate = _RATES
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


@dataclass(frozen=True)
class ModelAttempt:
    duration_ms: int
    error: str | None = None
    retrying: bool = False
    response_id: str | None = None
    request_id: str | None = None
    model: str | None = None
    usage: TokenUsage | None = None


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
        return response.read(_RESPONSE_BYTES + 1), response.headers.get("x-request-id")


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


class OpenAIModel:
    def __init__(self, config: ProviderConfig, *, env: Mapping[str, str] = os.environ,
                 send: Callable = _send, wait: Callable = sleep):
        self.provider = config.provider
        self.model = config.model
        self._config = config
        self._key = env.get("OPENAI_API_KEY", "").strip()
        if not self._key:
            raise ModelError("missing_openai_api_key")
        if self._key in self.model or not re.fullmatch(r"[!-~]+", self._key):
            raise ModelError("invalid_provider_configuration")
        self._send = send
        self._wait = wait

    def complete(self, messages, tools, schema, *, deadline, max_output_tokens, max_input_tokens,
                 max_attempts, on_attempt):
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
        body = exact_json(payload).encode("ascii")
        # Conservative local allowance, including space for hidden protocol framing.
        if len(body) + 512 > max_input_tokens:
            raise ModelError("input_token_allowance")
        request = Request(_ENDPOINT, data=body, method="POST", headers={
            "Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
        })
        attempt_budget = len(body) + 512 + max_output_tokens
        permitted = min(self._config.retries + 1, max_attempts,
                        (max_input_tokens + max_output_tokens) // attempt_budget)
        for attempt in range(permitted):
            started = monotonic()
            if started >= deadline:
                raise ModelError("execution_deadline")
            retry_after = None
            request_id = None
            try:
                raw, request_id = self._send(request, min(self._config.timeout_seconds, deadline - started))
            except HTTPError as exc:
                status = exc.code
                request_id = exc.headers.get("x-request-id") if exc.headers else None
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
                return self._response(raw, request_id, started, on_attempt)
            delay = min(8, 2 ** attempt)
            if retry_after is not None and math.isfinite(retry_after):
                delay = max(delay, retry_after)
            retry = retryable and attempt + 1 < permitted and monotonic() + delay < deadline
            if isinstance(request_id, str) and self._key in request_id:
                request_id = None
            on_attempt(ModelAttempt(round((monotonic() - started) * 1000), error, retry,
                                    request_id=_provider_id(request_id)))
            if not retry:
                raise ModelError(error)
            self._wait(delay)
        raise ModelError("model_attempt_limit")

    def _response(self, raw, request_id, started, on_attempt) -> ModelTurn:
        response_id = actual_model = usage = error = turn = None
        try:
            if len(raw) > _RESPONSE_BYTES or self._key.encode() in raw:
                raise ModelError("provider_response_rejected")
            data = parse_json(raw.decode("utf-8"))
            if self._key in exact_json(data):
                raise ModelError("provider_response_rejected")
            response_id = _provider_id(data["id"])
            actual_model = _provider_id(data["model"])
            raw_usage = data["usage"]
            usage = TokenUsage(raw_usage["prompt_tokens"], raw_usage["completion_tokens"],
                               (raw_usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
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
                                _provider_id(request_id), actual_model, usage))
        if error:
            raise ModelError(error)
        return turn
