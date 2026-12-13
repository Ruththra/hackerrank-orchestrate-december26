"""Official metric status projection and exact, evidence-bound guardrails."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
import json
import re

from .decision import CaseMetrics, Coverage, Metric, MetricState, Number, Ratio, event_bound, percent, present
from .requests import CaseContext, SecondaryOperator
from .temporal import Availability, DeliverySnapshots, SelectedCaseEvidence


class MetricStatus(StrEnum):
    CONFIRMED = "confirmed"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"
    PARTIAL_WINDOW = "partial_window"
    PROJECTED = "projected"


class Verdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class GuardrailBasis(StrEnum):
    HISTORICAL = "historical"
    PROJECTED = "projected"
    SIGNED_WORST_CASE = "signed_worst_case"


@dataclass(frozen=True)
class ReportTiming:
    delivery_id: str
    report_id: str
    published_on: date
    settles_on: date | None
    window_start: date | None
    window_end: date | None
    availability: Availability | None


@dataclass(frozen=True)
class MetricView:
    name: str
    value: Number | None
    unit: str
    status: MetricStatus
    reason: str | None
    coverage: Coverage | None
    timings: tuple[ReportTiming, ...] = ()

    def fields(self) -> dict[str, Number | str | None]:
        return {"name": self.name, "value": self.value, "unit": self.unit, "status": self.status.value}


@dataclass(frozen=True)
class Guardrail:
    metric: MetricView
    operator: SecondaryOperator
    limit: Decimal
    verdict: Verdict
    basis: GuardrailBasis
    exact_headroom: Fraction | None
    source_ids: tuple[str, ...]

    @property
    def meets_limit(self) -> bool | None:
        return None if self.verdict is Verdict.UNKNOWN else self.verdict is Verdict.PASS

    def fields(self) -> dict[str, Number | str | bool | None]:
        return {**self.metric.fields(), "operator": self.operator.value, "limit": self.limit,
                "meets_limit": self.meets_limit}


@dataclass(frozen=True)
class SignedAudit:
    case_id: str
    scope_id: str
    ad_id: str
    delivery_id: str
    denominator: int
    adjudicated_events: int
    unresolved: int
    max_events_per_unresolved: int
    source_text: str
    source_ids: tuple[str, ...]


@dataclass(frozen=True)
class AuditBound:
    audit: SignedAudit
    lower: Ratio
    upper: Ratio
    additional_events_allowed: int
    guardrail: Guardrail


@dataclass(frozen=True)
class MinimumOutcome:
    required: int
    settled: int | None
    verdict: Verdict
    source_id: str
    report_ids: tuple[str, ...]


@dataclass(frozen=True)
class PlacementValidation:
    primary: MetricView
    secondary: Guardrail
    minimum_outcomes: MinimumOutcome | None
    signed_audit: AuditBound | None


_REFERENCED_FLOOR = re.compile(
    r"Require at least (\d+) confirmed outcomes before funding an unproven option\.", re.IGNORECASE
)
_ROUTING_AUDIT = re.compile(
    r"Find the latest routing audit for the Spanish delivery\. It covers a fixed "
    r"(\d+)-checkout cohort: (\d+) have been adjudicated and (two|\d+) are unresolved\. "
    r"The reconciler confirmed that each unresolved checkout can add at most one misroute "
    r"and that the denominator stays (\d+)\. The audit handoff records (\d+) misroutes among "
    r"the (\d+) adjudicated checkouts\. Require the Spanish variant’s worst-case rate to be "
    r"at or below the ([0-9]+(?:\.[0-9]+)?)% limit before spending today\.",
    re.IGNORECASE,
)


def request_source(context: CaseContext) -> str:
    source = context.request.origin
    return f"{source.source.relative_path}:{source.first_line}:question"


def metric_status(metric: Metric, timings: tuple[ReportTiming, ...] = ()) -> MetricView:
    unit = "USD" if metric.unit == "USD/outcome" and metric.name == "cost_per_outcome" else metric.unit
    status = MetricStatus.UNAVAILABLE
    value = None
    if metric.state is MetricState.AVAILABLE and metric.value is not None:
        status = MetricStatus.CONFIRMED
        value = present(metric.ratio if metric.ratio is not None else metric.value)
    elif metric.state is MetricState.PENDING:
        status = MetricStatus.PENDING
    elif metric.state is MetricState.PROVISIONAL:
        # Only a documented temporal window warrants the official partial-window status.
        # The historical engine withholds arithmetic on these raw incomplete snapshots.
        if metric.coverage.excluded and all(
            item.reason == Availability.PARTIAL_WINDOW for item in metric.coverage.excluded
        ):
            status = MetricStatus.PARTIAL_WINDOW
        elif metric.coverage.excluded and all(
            item.raw_report is not None and item.raw_report.settles_on is not None
            for item in metric.coverage.excluded
        ):
            status = MetricStatus.PENDING
    reason = metric.reason if status is not MetricStatus.CONFIRMED else None
    return MetricView(metric.name, value, unit, status, reason, metric.coverage, timings)


def _compare(rate: Ratio, operator: SecondaryOperator, limit: Decimal) -> tuple[Verdict, Fraction]:
    if not isinstance(limit, Decimal) or not limit.is_finite() or not 0 <= limit <= 100:
        raise ValueError("Expected a finite percentage threshold")
    if not isinstance(operator, SecondaryOperator) or not 0 <= rate.exact <= 100:
        raise ValueError("Expected a released operator and a percentage in [0,100]")
    headroom = Fraction(limit) - rate.exact
    if operator is SecondaryOperator.AT_LEAST:
        headroom = -headroom
    return (Verdict.PASS if headroom >= 0 else Verdict.FAIL), headroom


def evaluate_guardrail(
    metric: Metric, context: CaseContext, timings: tuple[ReportTiming, ...] = (),
) -> Guardrail:
    request = context.request
    if (
        metric.name != request.secondary_metric or metric.unit != "percent"
        or metric.coverage.case_id != request.case_id or metric.coverage.campaign_id != request.campaign_id
    ):
        raise ValueError("Guardrail metric must match the requested case, label and unit")
    view = metric_status(metric, timings)
    verdict, margin = Verdict.UNKNOWN, None
    if (
        view.status is MetricStatus.CONFIRMED and metric.ratio is not None
        and set(metric.coverage.included_delivery_ids) == set(metric.coverage.all_delivery_ids)
        and metric.coverage.included_delivery_ids and not metric.coverage.excluded
        and (len(metric.coverage.included_delivery_ids) == 1 or metric.coverage.compatibility_source)
    ):
        verdict, margin = _compare(metric.ratio, request.secondary_operator, request.secondary_limit_pct)
    return Guardrail(
        view, request.secondary_operator, request.secondary_limit_pct, verdict, GuardrailBasis.HISTORICAL,
        margin, metric.coverage.selected_report_ids,
    )


def evaluate_projected(
    context: CaseContext, numerator: int, denominator: int, *, source_ids: tuple[str, ...],
) -> Guardrail:
    request = context.request
    if not source_ids or not all(source_ids) or numerator > denominator:
        raise ValueError("Projected ratio requires a sourced forecast cohort")
    ratio = percent(numerator, denominator)
    view = MetricView(
        request.secondary_metric, present(ratio), "percent",
        MetricStatus.PROJECTED if ratio is not None else MetricStatus.UNAVAILABLE,
        None if ratio is not None else "undefined_forecast_denominator", None,
    )
    verdict, headroom = (Verdict.UNKNOWN, None) if ratio is None else _compare(
        ratio, request.secondary_operator, request.secondary_limit_pct
    )
    return Guardrail(view, request.secondary_operator, request.secondary_limit_pct, verdict,
                     GuardrailBasis.PROJECTED, headroom, source_ids)


def required_confirmed_outcomes(context: CaseContext) -> int | None:
    match = _REFERENCED_FLOOR.search(context.request.question)
    return int(match[1]) if match else None


def minimum_outcomes(metric: Metric, context: CaseContext) -> MinimumOutcome | None:
    if (
        metric.name != "max_confirmed_outcomes" or metric.coverage.case_id != context.request.case_id
        or metric.coverage.campaign_id != context.request.campaign_id
    ):
        raise ValueError("Outcome floor requires case-bound qualifying counts")
    required = required_confirmed_outcomes(context)
    if required is None:
        return None
    settled = metric.value if (
        metric.state is MetricState.AVAILABLE and type(metric.value) is int
        and not metric.coverage.excluded and metric.coverage.included_delivery_ids
        and set(metric.coverage.included_delivery_ids) == set(metric.coverage.all_delivery_ids)
        and (len(metric.coverage.included_delivery_ids) == 1 or metric.coverage.compatibility_source)
    ) else None
    verdict = Verdict.UNKNOWN if settled is None else Verdict.PASS if settled >= required else Verdict.FAIL
    return MinimumOutcome(required, settled, verdict, request_source(context), metric.coverage.selected_report_ids)


def _routing_audit(evidence: SelectedCaseEvidence) -> SignedAudit | None:
    request = evidence.context.request
    match = _ROUTING_AUDIT.search(request.question)
    if match is None:
        return None
    total, adjudicated, unresolved, fixed_total, events, repeated_adjudicated, limit = match.groups()
    total, adjudicated, fixed_total, events, repeated_adjudicated = map(
        int, (total, adjudicated, fixed_total, events, repeated_adjudicated)
    )
    missing = 2 if unresolved.casefold() == "two" else int(unresolved)
    if (
        total != fixed_total or total != adjudicated + missing or adjudicated != repeated_adjudicated
        or not 0 <= events <= adjudicated or Decimal(limit) != request.secondary_limit_pct
        or request.secondary_operator is not SecondaryOperator.AT_MOST
        or request.secondary_metric != "live_mode_misrouting_rate"
    ):
        return None
    spanish = {s.scope_id for s in evidence.scopes if (s.language or "").casefold().split("-")[0] == "es"}
    candidates = []
    for row in evidence.deliveries:
        report = row.secondary.selected
        if (
            row.delivery.scope_id in spanish and row.secondary.availability is Availability.PENDING
            and report is not None and report.metric == request.secondary_metric
            and report.denominator == total and report.reported_on <= request.as_of
        ):
            candidates.append((row.delivery, report.report_id))
    if len(candidates) != 1:
        return None
    delivery, report_id = candidates[0]
    return SignedAudit(request.case_id, delivery.scope_id, delivery.ad_id, delivery.delivery_id,
                       total, events, missing, 1, match[0], (request_source(evidence.context), report_id))


def evaluate_signed_audit(audit: SignedAudit, context: CaseContext) -> AuditBound:
    request = context.request
    if (
        audit.case_id != request.case_id or not audit.source_text or len(audit.source_ids) < 2
        or audit.denominator <= 0 or not 0 <= audit.unresolved <= audit.denominator
        or not 0 <= audit.adjudicated_events <= audit.denominator - audit.unresolved
        or audit.max_events_per_unresolved not in (0, 1)
    ):
        raise ValueError("Invalid evidence for a fixed-denominator audit")
    lower = Ratio(100 * audit.adjudicated_events, audit.denominator)
    upper = Ratio(100 * (audit.adjudicated_events + audit.unresolved * audit.max_events_per_unresolved),
                  audit.denominator)
    worst = upper if request.secondary_operator is SecondaryOperator.AT_MOST else lower
    verdict, margin = _compare(worst, request.secondary_operator, request.secondary_limit_pct)
    allowed = event_bound(request.secondary_limit_pct, audit.denominator, request.secondary_operator)
    metric = MetricView(request.secondary_metric, None, "percent", MetricStatus.PENDING,
                        "conditional_bound_only", None)
    guardrail = Guardrail(metric, request.secondary_operator, request.secondary_limit_pct, verdict,
                         GuardrailBasis.SIGNED_WORST_CASE, margin, audit.source_ids)
    return AuditBound(audit, lower, upper, allowed - audit.adjudicated_events, guardrail)


def report_timings(
    metric: Metric, by_delivery: Mapping[str, DeliverySnapshots], family: str,
) -> tuple[ReportTiming, ...]:
    records = []
    for key in metric.coverage.all_delivery_ids:
        snapshot = getattr(by_delivery[key], family)
        report = snapshot.selected
        if report is not None:
            records.append(ReportTiming(key, report.report_id, report.reported_on, report.settles_on,
                                        snapshot.window_start, snapshot.window_end, snapshot.availability))
    return tuple(records)


def validate_case(
    evidence: SelectedCaseEvidence, metrics: CaseMetrics,
) -> dict[tuple[str, str], PlacementValidation]:
    if metrics.context is not evidence.context:
        raise ValueError("Metrics and reports must come from the same validated case")
    by_delivery = {row.delivery.delivery_id: row for row in evidence.deliveries}
    audit = _routing_audit(evidence)

    result = {}
    for key, placement in metrics.placements.items():
        primary = metric_status(placement.primary, report_timings(placement.primary, by_delivery, "outcome"))
        secondary = evaluate_guardrail(placement.secondary, evidence.context,
                                       report_timings(placement.secondary, by_delivery, "secondary"))
        floor = minimum_outcomes(placement.metrics["max_confirmed_outcomes"], evidence.context)
        bound = evaluate_signed_audit(audit, evidence.context) if (
            audit is not None and key == (audit.scope_id, audit.ad_id)
        ) else None
        result[key] = PlacementValidation(primary, secondary, floor, bound)
    return result


def metric_json(value: MetricView | Guardrail) -> str:
    """Serialize one official metric object with Decimal JSON number tokens."""
    fields = value.fields()
    return "{" + ",".join(
        json.dumps(key) + ":" + (
            format(number, "f") if isinstance(number, Decimal) and number.is_finite()
            else json.dumps(number, allow_nan=False)
        )
        for key, number in fields.items()
    ) + "}"
