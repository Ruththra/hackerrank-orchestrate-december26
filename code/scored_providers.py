"""Charge reservations for the explicit Stage 7 providers."""

from decimal import Decimal
from threading import BoundedSemaphore, Lock
from time import monotonic

from agent.multimodal import GeminiMultimodalClient
from agent.provider import FIREWORKS_DEEPSEEK_MODEL, FireworksModel, ModelError, OpenAIModel, TokenUsage, parse_json

MEDIA_MODEL = "gemini-3-flash-preview"
# Full context at the audio rate, plus the full model output ceiling including thinking.
MEDIA_ATTEMPT_RESERVATION = Decimal("1.245184")
_MEDIA_SLOTS = BoundedSemaphore(2)
_MEDIA_RATE_LOCK = Lock()
_media_paused_until = 0.0


def media_cost(usage):
    if usage is None:
        return None
    # Conservative with audio and with provider totals that omit modality splits.
    tokens = usage.input_tokens + (usage.tool_input_tokens or 0)
    return (Decimal(tokens) + 3 * max(0, usage.total_tokens - tokens)) / 1_000_000


class ScoredFireworks(FireworksModel):
    def __init__(self, config, *, checkpoints, case, attempt, env, **transport):
        super().__init__(config, env=env, **transport)
        if config.model != FIREWORKS_DEEPSEEK_MODEL:
            raise ModelError("unverified_scored_fireworks_model_pricing")
        self.checkpoints, self.case, self.attempt = checkpoints, case, attempt
        self.charge_id = None

    def _reserve_attempt(self, input_allowance, output_limit):
        cost = TokenUsage(input_allowance, output_limit, None).estimated_cost(self.model)
        self.charge_id = self.checkpoints.charge(self.case, self.attempt, "fireworks", cost)

    def complete(self, *args, on_attempt, **kwargs):
        def record(attempt):
            on_attempt(attempt)
            if attempt.usage and attempt.model == self.model:
                self.checkpoints.settle(self.charge_id, attempt.usage.estimated_cost(self.model))

        return super().complete(*args, on_attempt=record, **kwargs)


class ScoredJudge(ScoredFireworks):
    def _payload(self, messages, tools, schema, max_output_tokens):
        payload = OpenAIModel._payload(self, messages, tools, schema, max_output_tokens)
        del payload["store"]
        payload.update(service_tier="default", context_length_exceeded_behavior="error", reasoning_effort="none")
        return payload


class ScoredGemini(GeminiMultimodalClient):
    def __init__(self, *, checkpoints, case, attempt, api_key):
        super().__init__(model=MEDIA_MODEL, api_key=api_key, max_attempts=1, timeout_seconds=30)
        self.checkpoints, self.case, self.attempt = checkpoints, case, attempt

    def _post(self, url, headers, payload):
        global _media_paused_until
        payload["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "minimal"}
        with _MEDIA_SLOTS:
            with _MEDIA_RATE_LOCK:
                if monotonic() < _media_paused_until:
                    raise ModelError("media_provider_cooldown")
            charge = self.checkpoints.charge(self.case, self.attempt, "gemini", MEDIA_ATTEMPT_RESERVATION)
            try:
                raw = super()._post(url, headers, payload)
            except ModelError as error:
                message = str(error)
                status = message.removeprefix("provider_http_") if message.startswith("provider_http_") else ""
                if status.isdecimal() and 400 <= int(status) <= 599:
                    self.checkpoints.settle(charge, Decimal(0))
                if status == "429":
                    with _MEDIA_RATE_LOCK:
                        _media_paused_until = max(_media_paused_until, monotonic() + 30)
                raise
        try:
            parsed = parse_json(raw.decode("utf-8"))
            meta = parsed.get("usageMetadata")
            if not parsed.get("candidates") and (parsed.get("promptFeedback") or {}).get("blockReason"):
                self.checkpoints.settle(charge, Decimal(0))
            elif (parsed.get("modelVersion") in (None, MEDIA_MODEL) and isinstance(meta, dict)
                  and meta.get("promptTokenCount") is not None):
                usage = TokenUsage(meta["promptTokenCount"], meta.get("candidatesTokenCount", 0),
                                   meta.get("cachedContentTokenCount"), meta.get("thoughtsTokenCount"),
                                   meta.get("toolUsePromptTokenCount"), meta.get("totalTokenCount"))
                self.checkpoints.settle(charge, media_cost(usage))
        except (AttributeError, TypeError, UnicodeError, ValueError):
            pass
        return raw
