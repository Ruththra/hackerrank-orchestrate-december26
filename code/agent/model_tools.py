"""Model-facing projections of the case-bound Stage 2 tool surface."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .decision import event_bound, present
from .guardrails import MetricStatus, metric_status
from .provenance import exact_json
from .tools import CaseTools, ToolName, ToolResult


def object_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def array(items):
    return {"type": "array", "items": items}


TEXT = {"type": "string"}
NULL_TEXT = {"type": ["string", "null"]}
NULL_INT = {"type": ["integer", "null"]}
PAIR = object_schema(scope_id=TEXT, ad_id=TEXT)
TAXONOMY = (
    "rollout_guardrail", "observed_comparison", "benchmark_comparability", "creative_placement_gate",
    "unpriced_test", "funnel_reconciliation", "minimum_confirmed_evidence", "shared_cap",
    "priced_test", "exclusive_net_value_reservation", "indivisible_count_booking",
    "dated_unit_terms", "overlapping_fixed_options", "worst_case_authorization", "market_split",
    "profitability", "sensitivity", "forecast_uncertainty", "creative_recommendation", "aggregate_metrics",
)
REQUIREMENT = object_schema(
    topic={"type": "string", "enum": list(TAXONOMY)},
    question=TEXT,
)
INTERPRET = "interpret_request"
INTERPRET_SCHEMA = object_schema(requirements=array(REQUIREMENT))


@dataclass(frozen=True)
class Route:
    purpose: str
    filters: tuple[str, ...] = ()
    paged: bool = True


ROUTES = {
    ToolName.REQUEST: Route("Read the exact case request and campaign brief.", paged=False),
    ToolName.GUARDRAILS: Route("Get primary and secondary status, exact verdict, settlement and signed bounds.",
                               ("scope_id", "ad_id")),
    ToolName.CONSTRAINTS: Route("Get eligible dimensions, local and shared caps, bookings and test quote ingredients.",
                                ("scope_id", "ad_id")),
    ToolName.OWNED: Route("Get scoped delivery primitives such as spend, impressions and clicks.", ("delivery_id",)),
    ToolName.SNAPSHOTS: Route("Inspect selected outcome and secondary reports. Use view=funnel with a delivery ID to reconcile earlier events.",
                              ("delivery_id", "view")),
    ToolName.METRICS: Route("Get compatible placement aggregates, profitability, event headroom and reversal sensitivity.",
                            ("scope_id", "ad_id")),
    ToolName.PEERS: Route("Read detached peer observations. Assess goal, audience and window comparability.",
                           ("delivery_id",)),
    ToolName.COMPARISONS: Route("Read published comparison assignments, both arm results, design and coverage.",
                                 ("comparison_id",)),
    ToolName.CREATIVE: Route("Read exact authored copy and registered media descriptors for a served ad.",
                              ("ad_id", "delivery_id", "inventory"), False),
    ToolName.SEGMENTS: Route("Read measured intervals on the original video timeline and engagement.",
                               ("delivery_id",)),
}


def _function(name, purpose, schema, *, strict=True):
    return {"type": "function", "function": {
        "name": name, "description": purpose, "parameters": schema, "strict": strict,
    }}


def tool_definitions(*, interpreted: bool, inspection: bool = False) -> list[dict]:
    if not interpreted:
        return [_function(INTERPRET, "Record each explicit deliverable as a separate requirement before gathering more evidence.",
                          INTERPRET_SCHEMA)]
    definitions = []
    for name, route in ROUTES.items():
        properties = {key: NULL_TEXT for key in route.filters}
        if name is ToolName.SNAPSHOTS:
            properties["view"] = {"type": ["string", "null"], "enum": ["funnel", None]}
        if name is ToolName.CREATIVE:
            properties["ad_id"] = TEXT
            properties["inventory"] = {"type": ["string", "null"], "enum": ["owned", "peer", None]}
        if route.paged:
            properties.update(limit=NULL_INT, offset=NULL_INT)
        definitions.append(_function(name.value, route.purpose, object_schema(**properties)))
    if inspection:
        definitions.append(_function("inspect_served_creative",
                                     "Inspect the exact registered owned image or served video for a visible delivery.",
                                     object_schema(delivery_id=TEXT, asset_order={"type": "integer"})))
        definitions.append(_function("inspect_peer_image",
                                     "Inspect a registered image from a retrieved peer delivery for contextual comparison.",
                                     object_schema(delivery_id=TEXT, asset_order={"type": "integer"})))
        definitions.append(_function("review_experiment_feasibility",
                                     "Read verified rollout residual and signed experiment quote feasibility.", object_schema()))
    return definitions


def bind_arguments(name: ToolName, arguments: Mapping, *, rollout_on: str | None) -> dict:
    route = ROUTES[name]
    allowed = set(route.filters)
    if route.paged:
        allowed.update(("offset", "limit"))
    if set(arguments) - allowed:
        raise ValueError("unexpected argument; case identity, cutoff and rollout are host-owned")
    bound = {key: value for key, value in arguments.items() if value is not None}
    if route.paged:
        bound.setdefault("limit", 6)
        bound.setdefault("offset", 0)
    if name is ToolName.CREATIVE:
        bound.setdefault("inventory", "owned")
    if name is ToolName.CONSTRAINTS and rollout_on is not None:
        bound["rollout_on"] = rollout_on
    return bound


def _view(view):
    if view is None:
        return None
    coverage = view.coverage
    return {
        **view.fields(), "reason": view.reason, "timings": view.timings,
        "deliveries": coverage.all_delivery_ids if coverage else (),
        "reports": coverage.selected_report_ids if coverage else (),
    }


def _guardrail(value):
    return {
        **_view(value.metric), **value.fields(), "basis": value.basis,
        "exact_headroom": value.exact_headroom,
    }


def _validation(value):
    signed = value.signed_audit
    return {
        "primary": _view(value.primary), "secondary": _guardrail(value.secondary),
        "minimum_outcomes": value.minimum_outcomes,
        "signed_audit": None if signed is None else {
            "lower_pct": present(signed.lower), "upper_pct": present(signed.upper),
            "audit": signed.audit, "additional_events_allowed": signed.additional_events_allowed,
            "guardrail": _guardrail(signed.guardrail),
        },
    }


def _metrics(performance, context):
    metrics = {}
    for key, metric in performance.metrics.items():
        view = metric_status(metric)
        metrics[key] = {**view.fields(), "state": metric.state, "reason": metric.reason}
    numerator = metrics["secondary_numerator"]
    denominator = metrics["secondary_denominator"]
    boundary = None
    if (numerator["status"] == denominator["status"] == MetricStatus.CONFIRMED
            and denominator["value"] > 0):
        # Use exact source counts, preserving a fixed reviewed population.
        count = performance.metrics["secondary_denominator"].value
        boundary = event_bound(context.request.secondary_limit_pct, count, context.request.secondary_operator)
    return {
        "metrics": metrics, "financial": performance.financial, "fixed_denominator_event_boundary": boundary,
        "secondary_operator": context.request.secondary_operator,
        "outcome_reports": performance.primary.coverage.selected_report_ids,
        "secondary_reports": performance.secondary.coverage.selected_report_ids,
        "deliveries": performance.primary.coverage.all_delivery_ids,
    }


def _comparison(item):
    return {
        "comparison_id": item.comparison_id, "issues": item.issues, "exposure_basis": item.exposure_basis,
        "primary_difference": item.primary_difference, "secondary_difference": item.secondary_difference,
        "arms": [{
            "arm_id": arm.arm_id, "role": arm.role, "issues": arm.issues, "primitives": arm.primitives,
            "assignments": [{
                "delivery_id": row.delivery_id, "ad_id": row.ad_id, "scope": row.scope,
                "reported_on": row.reported_on, "assignment_method": row.assignment_method,
                "changed_element": row.changed_element, "held_fixed": row.held_fixed,
            } for row in arm.assignments],
            "primary": _view(arm.primary), "secondary": _guardrail(arm.secondary) if arm.secondary else None,
        } for arm in item.arms],
    }


def _constraint(item):
    return {
        "scope_id": item.scope.scope_id, "ad_id": item.ad_id, "eligibility": item.eligibility,
        "reasons": item.reasons, "ad_limit": item.ad_limit, "local_ceiling_usd": item.local_ceiling_usd,
        "reservations": item.reservations, "fixed_bookings": item.fixed_bookings,
        "restrictions": item.restrictions,
    }


def _creative(item):
    return {
        "ad_id": item.ad_id, "inventory": item.ad_source, "copy": item.copy, "headline": item.headline,
        "cta": item.cta, "format": item.format, "assets": [{
            "source_id": asset.relative_path, "order": asset.order, "type": asset.media_type,
            "status": asset.status, "duration_ms": asset.duration_ms,
        } for asset in item.assets],
        "deliveries": item.deliveries, "request_conditions": item.request_conditions,
        "clearance_issue": item.clearance_issue, "inspection_status": "not_inspected_by_stage3",
    }


def project(result: ToolResult, context) -> dict[str, Any]:
    data = result.data
    if result.tool is ToolName.REQUEST:
        return {"request": data.request_fields, "budget_usd": data.remaining_budget_usd,
                "brief": {key: item.value for key, item in data.brief_fields.items()},
                "testing_allowance_usd": data.testing_allowance_usd}
    if result.tool is ToolName.CREATIVE:
        return _creative(data)

    metadata = data.metadata
    items = data.items
    if result.tool is ToolName.GUARDRAILS:
        items = [{"scope_id": item.scope_id, "ad_id": item.ad_id, **_validation(item.validation)} for item in items]
    elif result.tool is ToolName.METRICS:
        items = [{"scope_id": item.scope_id, "ad_id": item.ad_id, **_metrics(item.performance, context)}
                 for item in items]
    elif result.tool is ToolName.CONSTRAINTS:
        items = [_constraint(item) for item in items]
    elif result.tool is ToolName.COMPARISONS:
        items = [_comparison(item) for item in items]
    elif result.tool is ToolName.SEGMENTS:
        items = [{
            "report_id": item.report_id, "delivery_id": item.delivery_id, "ad_id": item.ad_id,
            "scope_id": item.scope_id, "source_id": item.asset.relative_path if item.asset else None,
            "original_window": item.original_window, "inspection_window": item.inspection_window,
            "playbacks_at_start": item.playbacks_at_start, "playbacks_at_end": item.playbacks_at_end,
            "cta_clicks": item.cta_clicks, "retention_pct": present(item.retention_pct),
            "drop_off_pct": present(item.drop_off_pct),
            "cta_clicks_per_100_starts": present(item.cta_clicks_per_100_starts), "issue": item.issue,
        } for item in items]
    return {"items": items, "metadata": metadata, "page": result.page}


def invoke(case: CaseTools, context, name: ToolName, args: dict, *, max_bytes: int):
    result = case.call(name, args)
    if result.error:
        return result, exact_json({"error": result.error})
    if any(ref.published_on and ref.published_on > context.request.as_of for ref in result.sources):
        return result, exact_json({"error": {"code": "future_evidence_rejected"}})
    projected = project(result, context)
    projected["source_ids"] = sorted({ref.source_id for ref in result.sources})
    wire = exact_json(projected)
    if len(wire) > max_bytes:
        return result, exact_json({"error": {"code": "preview_too_large",
                                            "message": "Filter the evidence or request a smaller page."}})
    return result, wire
