"""Gemini Developer API adapter for the Stage 3 model protocol."""

from collections.abc import Mapping
from hashlib import sha256
import re
from time import monotonic

from .model_tools import INTERPRET
from .provenance import exact_json
from .provider import (
    ModelAttempt, ModelError, ModelTurn, TokenUsage, ToolCall,
    _HTTPModel, _RESPONSE_BYTES, _provider_id, parse_json,
)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
_FINISH = "submit_stage3_decision"
_FINISH_INSTRUCTION = (
    "When the evidence is sufficient, call submit_stage3_decision alone with the complete structured draft. "
    "Use evidence tools before that call as needed."
)
_FUNCTION_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,63}")


def _declaration(tool):
    function = tool["function"]
    return {"name": function["name"], "description": function["description"],
            "parametersJsonSchema": function["parameters"]}


def _history(messages):
    system = []
    contents = []
    pending = []
    for message in messages:
        role = message["role"]
        if role == "developer":
            if contents:
                raise ModelError("invalid_gemini_history")
            system.append({"text": message["content"]})
        elif role == "user":
            if pending:
                raise ModelError("invalid_gemini_history")
            contents.append({"role": "user", "parts": [{"text": message["content"]}]})
        elif role == "assistant":
            if pending:
                raise ModelError("invalid_gemini_history")
            native = message.get("provider_message")
            if native is None:
                raise ModelError("missing_gemini_history")
            calls = [part["functionCall"] for part in native["parts"] if "functionCall" in part]
            host_calls = message["tool_calls"]
            if len(calls) != len(host_calls):
                raise ModelError("invalid_gemini_history")
            pending = list(zip(host_calls, calls, strict=True))
            contents.append(native)
        elif role == "tool":
            if not pending:
                raise ModelError("invalid_gemini_history")
            host_call, native_call = pending.pop(0)
            if host_call["id"] != message["tool_call_id"]:
                raise ModelError("invalid_gemini_history")
            response = {"name": native_call["name"], "response": parse_json(message["content"])}
            if "id" in native_call:
                response["id"] = native_call["id"]
            if contents[-1]["role"] == "model":
                contents.append({"role": "user", "parts": []})
            contents[-1]["parts"].append({"functionResponse": response})
        else:
            raise ModelError("invalid_gemini_history")
    if pending:
        raise ModelError("invalid_gemini_history")
    return system, contents


def _usage(metadata) -> TokenUsage | None:
    if metadata is None:
        return None
    if not isinstance(metadata, Mapping):
        raise ValueError("invalid usage metadata")
    prompt, output = metadata.get("promptTokenCount"), metadata.get("candidatesTokenCount")
    if prompt is None or output is None:
        return None
    return TokenUsage(prompt, output, metadata.get("cachedContentTokenCount"),
                      metadata.get("thoughtsTokenCount"), metadata.get("toolUsePromptTokenCount"),
                      metadata.get("totalTokenCount"))


class GeminiModel(_HTTPModel):
    key_variable = "GEMINI_API_KEY"

    def complete(self, messages, tools, schema, *, deadline, max_output_tokens, max_input_tokens,
                 max_attempts, on_attempt):
        system, contents = _history(messages)
        generation = {"maxOutputTokens": max_output_tokens}
        if self._config.reasoning_effort is not None:
            generation["thinkingConfig"] = {"thinkingLevel": self._config.reasoning_effort.upper(),
                                            "includeThoughts": False}
        payload = {"contents": contents, "generationConfig": generation}
        interpretation = len(tools) == 1 and tools[0]["function"]["name"] == INTERPRET
        if tools:
            declarations = [_declaration(tool) for tool in tools]
            if not interpretation:
                declarations.append({"name": _FINISH, "description": _FINISH_INSTRUCTION,
                                     "parametersJsonSchema": schema})
                system.append({"text": _FINISH_INSTRUCTION})
            payload["tools"] = [{"functionDeclarations": declarations}]
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
        else:
            generation.update(responseMimeType="application/json", responseJsonSchema=schema)
        if system:
            payload["systemInstruction"] = {"parts": system}
        return self._generate(f"{_ENDPOINT}/{self.model}:generateContent", {"x-goog-api-key": self._key},
                              payload, deadline=deadline, max_output_tokens=max_output_tokens,
                              max_input_tokens=max_input_tokens, max_attempts=max_attempts, on_attempt=on_attempt)

    def _response(self, raw, request_id, started, on_attempt, attempt_budget) -> ModelTurn:
        response_id = actual_model = usage = error = turn = None
        try:
            if len(raw) > _RESPONSE_BYTES or self._key.encode() in raw:
                raise ModelError("provider_response_rejected")
            data = parse_json(raw.decode("utf-8"))
            if self._key in exact_json(data):
                raise ModelError("provider_response_rejected")
            response_id = _provider_id(data.get("responseId"))
            actual_model = _provider_id(data.get("modelVersion"))
            usage = _usage(data.get("usageMetadata"))
            if data.get("promptFeedback", {}).get("blockReason"):
                raise ModelError("provider_refusal")
            candidates = data.get("candidates")
            if not isinstance(candidates, list) or len(candidates) != 1:
                raise ValueError("expected exactly one candidate")
            candidate = candidates[0]
            reason = candidate.get("finishReason")
            if reason == "MAX_TOKENS":
                raise ModelError("provider_output_limit")
            if reason in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"):
                raise ModelError("provider_refusal")
            if reason == "MALFORMED_FUNCTION_CALL":
                raise ModelError("provider_malformed_function_call")
            if reason != "STOP":
                raise ModelError("provider_completion_unavailable")
            turn = self._candidate(candidate["content"], response_id, raw)
        except ModelError as exc:
            error = str(exc)
        except (AttributeError, TypeError, KeyError, ValueError, RecursionError):
            error = "malformed_provider_response"
        on_attempt(ModelAttempt(round((monotonic() - started) * 1000), error, False, response_id,
                                _provider_id(request_id), actual_model, usage, None if usage else attempt_budget))
        if error:
            raise ModelError(error)
        return turn

    @staticmethod
    def _candidate(content, response_id, raw):
        parts = content.get("parts")
        if content.get("role") != "model" or not isinstance(parts, list) or not parts:
            raise ValueError("invalid model content")
        calls, text = [], []
        # Local IDs are only for orchestration. Native responses echo a Gemini ID only when supplied.
        digest = sha256(raw if response_id is None else response_id.encode()).hexdigest()[:32]
        for index, part in enumerate(parts):
            if "functionCall" in part:
                function = part["functionCall"]
                name, args = function["name"], function.get("args", {})
                if (not isinstance(name, str) or not _FUNCTION_NAME.fullmatch(name) or type(args) is not dict
                        or ("id" in function and not isinstance(function["id"], str))):
                    raise ValueError("invalid native call")
                call_id = function.get("id") or f"gemini_{digest}_{index}"
                if not _provider_id(call_id):
                    raise ValueError("invalid native call ID")
                calls.append(ToolCall(call_id, name, exact_json(args)))
            elif "text" in part and not part.get("thought"):
                text.append(part["text"])
        if any(call.name == _FINISH for call in calls):
            if len(calls) != 1:
                raise ModelError("provider_mixed_decision_and_tool_calls")
            return ModelTurn(content=calls[0].arguments)
        if calls:
            # Preserve the provider-issued model turn verbatim for signed continuation.
            return ModelTurn(calls=tuple(calls), native_message=content)
        if not text:
            raise ValueError("missing generated text")
        return ModelTurn(content="".join(text))
