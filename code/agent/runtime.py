"""One bounded, evidence-grounded decision loop per case."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
import math
from pathlib import Path
from time import monotonic

from .model_tools import INTERPRET, ROUTES, bind_arguments, invoke, object_schema, tool_definitions
from .provider import Model, ModelAttempt, ModelError, parse_json
from .provenance import exact_json
from .requests import CaseContext
from .synthesis import (
    DRAFT_SCHEMA, Decision, Draft, Ledger, Preview, Requirement, interpret, materialize,
    validate_decision, validate_draft,
)
from .tools import EvidenceTools, ToolName, ToolTrace


class Completion(StrEnum):
    STAGE3_VALIDATED = "stage3_validated"
    FAILED = "failed"


@dataclass(frozen=True)
class Limits:
    model_calls: int = 14
    provider_attempts: int = 18
    tool_calls: int = 28
    corrections: int = 2
    output_tokens_per_call: int = 3500
    total_tokens: int = 160_000
    context_bytes: int = 48_000
    preview_bytes: int = 18_000
    duration_seconds: float = 150

    def __post_init__(self):
        counts = (self.model_calls, self.provider_attempts, self.tool_calls,
                  self.output_tokens_per_call, self.total_tokens, self.context_bytes, self.preview_bytes)
        if any(type(count) is not int or count <= 0 for count in counts):
            raise ValueError("Execution limits must be positive integers")
        if (type(self.corrections) is not int or self.corrections < 0
                or not math.isfinite(self.duration_seconds) or self.duration_seconds <= 0):
            raise ValueError("Invalid correction count or execution duration")


@dataclass(frozen=True)
class Usage:
    model_calls: int
    provider_attempts: int
    reported_attempts: int
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: Decimal | None
    retry_count: int
    failed_attempts: int
    provider_ms: int
    failed_provider_ms: int
    model_overhead_ms: int


@dataclass(frozen=True)
class Stage3Result:
    case_id: str
    campaign_id: str
    as_of: date
    release_id: str | None
    provider: str
    model: str
    prompt_version: str
    status: Completion
    duration_ms: int
    tool_calls: int
    tool_ms: int
    corrections: int
    requirements: tuple[Requirement, ...]
    draft: Draft | None
    decision: Decision | None
    error: str | None
    usage: Usage
    events: tuple[dict, ...]
    evidence_trace: tuple[ToolTrace, ...]

    def to_json(self) -> str:
        return exact_json({"trace_schema": "stage3.1", "run": self})


@dataclass
class _State:
    context: CaseContext
    ledger: Ledger = field(default_factory=Ledger)
    requirements: tuple[Requirement, ...] = ()
    messages: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    attempts: list[ModelAttempt] = field(default_factory=list)
    repeated: dict[str, str] = field(default_factory=dict)
    call_ids: set[str] = field(default_factory=set)
    model_calls: int = 0
    tool_calls: int = 0
    corrections: int = 0
    model_ms: int = 0
    proposed: dict | None = None
    patch_fields: tuple[str, ...] = ()
    draft: Draft | None = None
    decision: Decision | None = None

    def record_attempt(self, attempt: ModelAttempt):
        self.attempts.append(attempt)
        self.events.append({"type": "provider_attempt", "model_call": self.model_calls, "attempt": attempt})

    def usage(self) -> Usage:
        counts = [attempt.usage for attempt in self.attempts if attempt.usage is not None]
        cached = [count.cached_input_tokens for count in counts]
        costs = [attempt.usage.estimated_cost(attempt.model)
                 for attempt in self.attempts if attempt.usage is not None]
        durations = sum(item.duration_ms for item in self.attempts)
        return Usage(
            self.model_calls, len(self.attempts), len(counts),
            sum(count.input_tokens for count in counts) if counts else None,
            sum(count.output_tokens for count in counts) if counts else None,
            sum(cached) if cached and None not in cached else None,
            sum(count.total_tokens for count in counts) if counts else None,
            sum(costs, Decimal(0)) if costs and None not in costs else None,
            sum(item.retrying for item in self.attempts),
            sum(item.error is not None for item in self.attempts), durations,
            sum(item.duration_ms for item in self.attempts if item.error),
            max(0, self.model_ms - durations),
        )


class CaseAgent:
    def __init__(self, evidence: EvidenceTools, model: Model, *, limits: Limits = Limits()):
        self.evidence = evidence
        self.model = model
        self.limits = limits
        self._prompt = (Path(__file__).resolve().parents[1] / "prompts" / "stage3.md").read_text(encoding="utf-8")
        self._prompt_version = "stage3-" + sha256(self._prompt.encode()).hexdigest()[:12]

    def run(self, context: CaseContext, *, authorized_rollout_on: date | None = None) -> Stage3Result:
        case = self.evidence.bind(context, authorized_rollout_on=authorized_rollout_on)
        state = _State(context)
        started = monotonic()
        deadline = started + self.limits.duration_seconds
        state.messages.append({"role": "developer", "content": self._prompt})
        request = context.request
        trusted = {
            "case_id": request.case_id, "campaign_id": request.campaign_id, "as_of": request.as_of,
            "decision_deadline": request.decision_deadline, "budget_usd": context.budget_usd,
            "objective": request.objective, "qualifying_event": request.success_event,
            "secondary_metric": request.secondary_metric, "secondary_operator": request.secondary_operator,
            "secondary_limit_pct": request.secondary_limit_pct, "authorized_rollout_on": authorized_rollout_on,
            "services": {"optimization": "unavailable", "multimodal_inspection": "unavailable",
                         "experiment_feasibility": "unavailable"},
        }
        state.events.append({"type": "case_context", **trusted})
        horizon = authorized_rollout_on.isoformat() if authorized_rollout_on else None
        error = None
        try:
            baseline = {"trusted_context": trusted, "evidence": {}}
            for name in (ToolName.REQUEST, ToolName.GUARDRAILS, ToolName.CONSTRAINTS):
                baseline["evidence"][name] = self._baseline(state, case, name, horizon, deadline)
            state.messages.append({"role": "user", "content": exact_json(baseline)})
            self._run_loop(state, case, horizon, deadline)
        except ModelError as exc:
            error = str(exc)
            state.events.append({"type": "failure", "code": error})
        evidence_trace = case.traces
        return Stage3Result(
            request.case_id, request.campaign_id, request.as_of, case.case.release_id, self.model.provider,
            self.model.model, self._prompt_version, Completion.FAILED if error else Completion.STAGE3_VALIDATED,
            round((monotonic() - started) * 1000), state.tool_calls,
            round(sum(item.elapsed_ns for item in evidence_trace) / 1_000_000), state.corrections,
            state.requirements, state.draft if not error else None, state.decision if not error else None,
            error, state.usage(), tuple(state.events), evidence_trace,
        )

    @staticmethod
    def _check_time(deadline):
        if monotonic() >= deadline:
            raise ModelError("execution_deadline")

    def _baseline(self, state, case, name, horizon, deadline):
        args = bind_arguments(name, {}, rollout_on=horizon)
        while True:
            self._check_time(deadline)
            payload = self._evidence(state, case, name, args, origin="baseline")
            if "error" not in payload:
                return payload
            if payload["error"]["code"] not in ("preview_too_large", "response_too_large") or args.get("limit", 1) <= 1:
                raise ModelError(f"baseline_unavailable_{name}")
            args = {**args, "limit": args["limit"] // 2}

    def _turn(self, state, deadline):
        self._check_time(deadline)
        remaining_attempts = self.limits.provider_attempts - len(state.attempts)
        if state.model_calls >= self.limits.model_calls or remaining_attempts <= 0:
            raise ModelError("model_call_limit")
        if len(exact_json(state.messages)) > self.limits.context_bytes:
            raise ModelError("context_byte_limit")
        remaining_tokens = self.limits.total_tokens - (state.usage().total_tokens or 0)
        output = min(self.limits.output_tokens_per_call, remaining_tokens)
        if output <= 0 or remaining_tokens <= output:
            raise ModelError("total_token_limit")
        schema = DRAFT_SCHEMA
        if state.patch_fields:
            schema = object_schema(**{key: DRAFT_SCHEMA["properties"][key] for key in state.patch_fields})
        # During correction, restrict the response to the rejected fields from the prior draft.
        tools = [] if state.patch_fields else tool_definitions(interpreted=bool(state.requirements))
        state.model_calls += 1
        started = monotonic()
        try:
            turn = self.model.complete(
                state.messages, tools, schema, deadline=deadline, max_output_tokens=output,
                max_input_tokens=remaining_tokens - output, max_attempts=remaining_attempts,
                on_attempt=state.record_attempt,
            )
        finally:
            state.model_ms += round((monotonic() - started) * 1000)
        self._check_time(deadline)
        if (state.usage().total_tokens or 0) > self.limits.total_tokens:
            raise ModelError("total_token_limit")
        return turn

    def _run_loop(self, state, case, horizon, deadline):
        while state.decision is None:
            turn = self._turn(state, deadline)
            if turn.calls:
                if turn.content or state.patch_fields:
                    raise ModelError("unexpected_tool_turn")
                self._dispatch(state, case, horizon, turn.calls, deadline)
                continue
            if not state.requirements:
                self._correct(state, {"draft": "Call interpret_request before synthesizing."})
                continue
            try:
                proposed = parse_json(turn.content) if isinstance(turn.content, str) else None
            except (ValueError, RecursionError):
                proposed = None
            if state.patch_fields:
                if type(proposed) is dict and set(proposed) == set(state.patch_fields):
                    proposed = {**state.proposed, **proposed}
                else:
                    self._correct(state, {field: "Return exactly the requested patch fields." for field in state.patch_fields})
                    continue
            state.proposed = proposed
            draft, issues = validate_draft(proposed, state.requirements, state.ledger, state.context)
            if issues:
                self._correct(state, issues)
                continue
            self._check_time(deadline)
            decision = materialize(draft, state.ledger, state.context)
            try:
                validate_decision(decision, state.ledger, state.context)
            except ValueError:
                raise ModelError("published_decision_validation_failed") from None
            self._check_time(deadline)
            state.events.append({"type": "validation", "status": "passed"})
            state.draft = draft
            state.decision = decision

    def _correct(self, state, issues):
        state.events.append({"type": "validation", "status": "rejected", "fields": issues})
        if state.corrections >= self.limits.corrections:
            raise ModelError("decision_correction_limit")
        state.corrections += 1
        state.patch_fields = () if "draft" in issues else tuple(issues)
        # Supply only rejected fields so unaffected decisions cannot drift during repair.
        rejected = {}
        if state.patch_fields and isinstance(state.proposed, dict):
            for key in state.patch_fields:
                value = state.proposed.get(key)
                if len(exact_json(value)) <= 4000:
                    rejected[key] = value
        state.messages.append({"role": "user", "content": exact_json({
            "repair": issues, "prior_rejected_fields_untrusted": rejected,
            "requirement_count": len(state.requirements),
        })})
        state.events.append({"type": "correction", "number": state.corrections, "fields": tuple(issues)})

    def _consume_tool(self, state):
        if state.tool_calls >= self.limits.tool_calls:
            raise ModelError("tool_call_limit")
        state.tool_calls += 1

    def _evidence(self, state, case, name, args, *, origin, call_id=None):
        self._consume_tool(state)
        key = exact_json([name, args])
        event = {"type": "tool", "model_call": state.model_calls, "origin": origin,
                 "call_id": call_id, "name": name}
        reference = state.repeated.get(key)
        if reference:
            payload = {"existing_result_ref": reference, "message": "Use the earlier result already in context."}
            state.events.append({**event, "status": "reused", "result_ref": reference})
            return payload
        result, wire = invoke(case, state.context, name, args, max_bytes=self.limits.preview_bytes)
        payload = parse_json(wire)
        trace = case.traces[-1]
        event.update(arguments=trace.arguments, stage2_sequence=trace.call_id,
                     result_digest=trace.result_sha256, duration_ns=trace.elapsed_ns)
        if "error" in payload:
            state.events.append({**event, "status": "rejected", "error": payload["error"]})
            return payload
        reference = f"r{len(state.ledger.previews) + 1}"
        state.repeated[key] = reference
        state.ledger.add(reference, Preview(result, payload))
        state.events.append({**event, "status": "ok", "result_ref": reference, "source_ids": payload["source_ids"],
                             "preview": payload})
        return {"result_ref": reference, **payload}

    def _dispatch(self, state, case, horizon, calls, deadline):
        # Each provider turn uses sequential native calling. Reject invalid or replayed call identities.
        if len(calls) != 1 or any(call.call_id in state.call_ids for call in calls):
            raise ModelError("invalid_tool_call_sequence")
        call = calls[0]
        state.call_ids.add(call.call_id)
        self._check_time(deadline)
        if len(call.arguments) > 5000:
            raise ModelError("tool_argument_byte_limit")
        name = call.name
        try:
            args = parse_json(call.arguments)
            if type(args) is not dict:
                raise ValueError("expected a JSON object")
            if not state.requirements and name == INTERPRET:
                requirements = interpret(args, state.context)
                self._consume_tool(state)
                state.requirements = requirements
                payload = {"requirements": [{"requirement": index, "topic": item.topic, "question": item.question}
                                            for index, item in enumerate(requirements, 1)]}
                state.events.append({"type": "tool", "model_call": state.model_calls, "name": INTERPRET,
                                     "call_id": call.call_id, "status": "ok", **payload})
            elif not state.requirements or name not in ROUTES:
                raise ValueError("tool unavailable at this step")
            else:
                tool = ToolName(name)
                bound = bind_arguments(tool, args, rollout_on=horizon)
                payload = self._evidence(state, case, tool, bound, origin="model", call_id=call.call_id)
        except (TypeError, ValueError, RecursionError):
            self._consume_tool(state)
            payload = {"error": {"code": "invalid_tool_request",
                                 "message": "Use an authorized tool with the required arguments and case evidence."}}
            state.events.append({"type": "tool", "model_call": state.model_calls, "call_id": call.call_id,
                                 "name": name if name in ROUTES or name == INTERPRET else "unregistered",
                                 "status": "rejected", "error": payload["error"],
                                 "argument_digest": sha256(call.arguments.encode()).hexdigest()})
            arguments = "{}"
        else:
            arguments = call.arguments
        state.messages.extend((
            {"role": "assistant", "content": None, "tool_calls": [{
                "id": call.call_id, "type": "function", "function": {"name": name, "arguments": arguments},
            }]},
            {"role": "tool", "tool_call_id": call.call_id, "content": exact_json(payload)},
        ))
