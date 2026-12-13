"""Validate recorded evidence tool calls by replaying against a fresh reader."""

from collections.abc import Iterable, Mapping
from datetime import date
import json

from .evidence import EvidenceError
from .provenance import exact_json, result_digest
from .tools import CaseTools, ErrorCode, EvidenceTools, SCHEMA_VERSION, ToolError, ToolName, ToolResult


_PREDISPATCH_ERRORS = {
    ErrorCode.UNKNOWN_TOOL: {"Unknown evidence tool"},
    ErrorCode.INVALID_ARGUMENTS: {
        "Unexpected tool argument", "Expected an ISO rollout date", "Expected a calendar rollout date",
        "Creative requires an advertisement identity", "Funnel view requires a delivery identity",
        *(f"Invalid {field}" for field in (
            "ad_id", "scope_id", "delivery_id", "comparison_id", "inventory", "offset", "limit",
        )),
    },
    ErrorCode.UNAUTHORIZED_HORIZON: {"Rollout date has no authorization for this case"},
}


def _unique_object(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("Repeated trace JSON field")
    return result


def _invalid_number(text):
    raise ValueError(f"Invalid JSON constant {text}")


def verify_replay(
    lines: Iterable[str], run: EvidenceTools, *, authorized_rollouts: Mapping[str, date] | None = None,
    first_call_id: int = 1,
) -> int:
    """Check ordering, identities, sources, arguments and digests using a fresh run.

    Rejected pre-dispatch inputs are intentionally redacted. Verify their recorded
    error envelope instead of supplying new arguments that were never dispatched.
    A case slice may begin after earlier calls in the parent run.
    """
    if run.traces:
        raise ValueError("Replay requires a fresh evidence tool run")
    if type(first_call_id) is not int or first_call_id < 1:
        raise ValueError("Invalid first trace call ID")
    bound: dict[str, CaseTools] = {}
    verified = 0
    for ordinal, line in enumerate(lines, first_call_id):
        try:
            record = json.loads(line, object_pairs_hook=_unique_object, parse_constant=_invalid_number)
            if type(record["call_id"]) is not int or record["call_id"] != ordinal:
                raise ValueError("Invalid trace call order")
            if type(record["elapsed_ns"]) is not int or record["elapsed_ns"] < 0:
                raise ValueError("Invalid trace duration")
            case_id = record["case"]["case_id"]
            session = bound.get(case_id)
            if session is None:
                session = run.bind(run.registry.case(case_id),
                                   authorized_rollout_on=(authorized_rollouts or {}).get(case_id))
                bound[case_id] = session
            if record["case"] != json.loads(exact_json(session.case)):
                raise ValueError("Trace case, cutoff, or release does not match the bound context")
            if record["schema_version"] != SCHEMA_VERSION or type(record["replayable"]) is not bool:
                raise ValueError("Invalid trace schema")
            if record["replayable"]:
                tool = ToolName(record["tool"])
                response = session.call(tool, record["arguments"])
                actual = session.traces[-1]
                expected = json.loads(actual.to_json())
                expected["call_id"] = ordinal
                expected["elapsed_ns"] = record["elapsed_ns"]
                if expected != record or actual.result_sha256 != result_digest(response):
                    raise ValueError("Trace does not match freshly retrieved evidence")
            else:
                _check_redacted(record, session)
            verified += 1
        except (EvidenceError, KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Trace call {ordinal} failed verification: {error}") from error
    return verified


def _check_redacted(record: dict, session: CaseTools) -> None:
    error = record["error"]
    code = ErrorCode(error["code"])
    if error["message"] not in _PREDISPATCH_ERRORS.get(code, ()) or error["source_code"] is not None:
        raise ValueError("Invalid pre-dispatch rejection")
    tool = ToolName(record["tool"]) if record["tool"] is not None else None
    if (tool is None) != (code is ErrorCode.UNKNOWN_TOOL):
        raise ValueError("Rejected tool identity does not match rejection reason")
    if code is ErrorCode.UNAUTHORIZED_HORIZON and tool is not ToolName.CONSTRAINTS:
        raise ValueError("Unexpected rollout rejection")
    if error["message"] == "Funnel view requires a delivery identity" and tool is not ToolName.SNAPSHOTS:
        raise ValueError("Unexpected funnel rejection")
    response = ToolResult(SCHEMA_VERSION, session.case, tool, {},
                          error=ToolError(code, error["message"]))
    expected = {
        "schema_version": SCHEMA_VERSION, "call_id": record["call_id"], "case": record["case"],
        "tool": tool, "arguments": {}, "status": "error",
        "error": {"code": code, "message": error["message"], "source_code": None},
        "sources": [], "result_sha256": result_digest(response),
        "elapsed_ns": record["elapsed_ns"], "replayable": False,
    }
    if expected != record:
        raise ValueError("Redacted rejection does not match its trace digest or schema")
