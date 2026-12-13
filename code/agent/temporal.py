"""Point-in-time selection over the independently retrieved report candidates."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
import re
from typing import Generic, TypeVar

from .evidence import EvidenceError, EvidenceErrorCode
from .relational import (
    AdEvidence,
    CaseRelationalEvidence,
    DeliveryEvidence,
    DeliveryPrimitives,
    OutcomeCandidate,
    PeerEvidence,
    ScopeEvidence,
    SecondaryCandidate,
)
from .requests import CaseContext


class SelectionState(StrEnum):
    SELECTED = "selected"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"


class Availability(StrEnum):
    OBSERVED = "observed"
    PENDING = "pending"
    PROVISIONAL = "provisional"
    PARTIAL_WINDOW = "partial_window"
    MISSING_VALUE = "missing_value"
    UNUSABLE_DENOMINATOR = "unusable_denominator"


class Settlement(StrEnum):
    NO_EXPECTED_DATE = "no_expected_date"
    EXPECTED_BY_CUTOFF = "expected_by_cutoff"
    EXPECTED_AFTER_CUTOFF = "expected_after_cutoff"


class LimitState(StrEnum):
    UNPUBLISHED = "unpublished"
    HORIZON_UNRESOLVED = "horizon_unresolved"
    FUTURE_EFFECTIVE = "future_effective"
    EXPIRED = "expired"
    APPLICABLE = "applicable"
    CONFLICTING_DATES = "conflicting_dates"


@dataclass(frozen=True)
class LimitTiming:
    state: LimitState
    effective_at_cutoff: bool | None = None
    precedence: tuple[date, date] | None = None


@dataclass(frozen=True)
class TemporalPolicy:
    context: CaseContext

    @property
    def cutoff(self) -> date:
        return self.context.request.as_of

    @property
    def decision_deadline(self) -> date:
        return self.context.request.decision_deadline

    def visible(self, available_on: date) -> bool:
        return available_on <= self.cutoff

    def limit_timing(
        self,
        *,
        reported_on: date,
        effective_on: date,
        rollout_on: date | None = None,
        effective_through: date | None = None,
    ) -> LimitTiming:
        """Classify known terms against an explicitly authorized rollout day."""
        if not self.visible(reported_on):
            return LimitTiming(LimitState.UNPUBLISHED)
        if effective_through is not None and effective_through < effective_on:
            return LimitTiming(LimitState.CONFLICTING_DATES)
        current = self.cutoff >= effective_on and (
            effective_through is None or self.cutoff <= effective_through
        )
        if rollout_on is None:
            return LimitTiming(LimitState.HORIZON_UNRESOLVED, current)
        if rollout_on < effective_on:
            return LimitTiming(LimitState.FUTURE_EFFECTIVE, current)
        if effective_through is not None and rollout_on > effective_through:
            return LimitTiming(LimitState.EXPIRED, current)
        return LimitTiming(LimitState.APPLICABLE, current, (effective_on, reported_on))


Report = TypeVar("Report", OutcomeCandidate, SecondaryCandidate)


@dataclass(frozen=True)
class SnapshotSelection(Generic[Report]):
    label: str
    state: SelectionState
    reason: str
    selected: Report | None = None
    superseded_report_ids: tuple[str, ...] = ()
    ambiguous_report_ids: tuple[str, ...] = ()
    availability: Availability | None = None
    settlement: Settlement | None = None
    window_start: date | None = None
    window_end: date | None = None
    measurement_changed: bool = False

    @property
    def metric_primitives(self) -> Report | None:
        """Expose only a temporally observed snapshot for later metric arithmetic."""
        return self.selected if self.availability is Availability.OBSERVED else None


@dataclass(frozen=True)
class DeliverySnapshots:
    delivery: DeliveryPrimitives
    outcome: SnapshotSelection[OutcomeCandidate]
    secondary: SnapshotSelection[SecondaryCandidate]


@dataclass(frozen=True)
class PeerDeliverySnapshots:
    delivery: DeliveryPrimitives
    outcomes: tuple[SnapshotSelection[OutcomeCandidate], ...]
    secondary: tuple[SnapshotSelection[SecondaryCandidate], ...]


@dataclass(frozen=True)
class SelectedCaseEvidence:
    context: CaseContext
    scopes: tuple[ScopeEvidence, ...]
    ads: tuple[AdEvidence, ...]
    deliveries: tuple[DeliverySnapshots, ...]


@dataclass(frozen=True)
class SelectedPeerEvidence:
    context: CaseContext
    scopes: tuple[ScopeEvidence, ...]
    ads: tuple[AdEvidence, ...]
    deliveries: tuple[PeerDeliverySnapshots, ...]
    comparison_status: str = PeerEvidence.comparison_status


def _invalid(detail: str) -> EvidenceError:
    return EvidenceError(EvidenceErrorCode.RELATIONAL_INTEGRITY, detail)


def _validate_packet(policy: TemporalPolicy, packet: CaseRelationalEvidence | PeerEvidence) -> None:
    if packet.context is not policy.context:
        raise EvidenceError(
            EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected the evidence packet for this exact case context"
        )
    peer = isinstance(packet, PeerEvidence)
    request = policy.context.request
    expected_case = None if peer else request.case_id
    expected_source = "peer" if peer else "campaign"
    scope_ids = {scope.scope_id for scope in packet.scopes}
    ad_ids = {ad.ad_id for ad in packet.ads}
    if len(scope_ids) != len(packet.scopes) or len(ad_ids) != len(packet.ads):
        raise _invalid("Duplicate identities in the evidence packet")
    if any(
        scope.case_id != expected_case or
        (peer and (scope.eligible is not None or scope.max_spend_usd is not None))
        for scope in packet.scopes
    ):
        raise _invalid("The packet contains a scope outside its evidence route")
    if any(ad.campaign_id != request.campaign_id or ad.ad_source != expected_source for ad in packet.ads):
        raise _invalid("The packet contains an advertisement outside its evidence route")
    seen = set()
    served_ads = set()
    served_scopes = set()
    for row in packet.deliveries:
        if not policy.visible(row.delivery_date):
            raise _invalid("The packet contains a delivery outside the evidence cutoff")
        if row.delivery_id in seen or row.scope_id not in scope_ids or row.ad_id not in ad_ids:
            raise _invalid("The packet contains a duplicate or unrouted delivery")
        seen.add(row.delivery_id)
        served_ads.add(row.ad_id)
        served_scopes.add(row.scope_id)
    if served_ads != ad_ids or (peer and served_scopes != scope_ids):
        raise _invalid("The packet contains catalog records outside its visible deliveries")


def _visible_reports(
    policy: TemporalPolicy,
    delivery: DeliveryPrimitives,
    candidates: tuple[Report, ...],
    report_deliveries: dict[str, str],
) -> tuple[Report, ...]:
    by_id: dict[str, Report] = {}
    for report in candidates:
        if not policy.visible(report.reported_on):
            continue
        if report.delivery_id != delivery.delivery_id:
            raise _invalid("A visible report belongs to another delivery")
        if report_deliveries.setdefault(report.report_id, report.delivery_id) != report.delivery_id:
            raise _invalid("A visible report identity is shared across deliveries")
        if report.reported_on < delivery.delivery_date or (
            report.settles_on is not None and report.settles_on < report.reported_on
        ):
            raise _invalid("A visible report has invalid reporting or settlement chronology")
        if by_id.setdefault(report.report_id, report) != report:
            raise _invalid("A visible report identity has conflicting source records")
    return tuple(by_id.values())


# Recognize explicit release descriptions of incomplete observation. Other
# definition text remains available for the later applicability checks.
_PARTIAL_NOTES = (
    "the final day is a partial export", "the final day is incomplete",
    "only the first six hours of the following day",
)
_PROVISIONAL_NOTES = (
    "migration reconciliation pending",
    "operational dashboard export", "qualification review still open", "dashboard placeholder",
)
_REPORT_WINDOW = re.compile(r"Reporting window ([0-9]{4}-[0-9]{2}-[0-9]{2}) through ([0-9]{4}-[0-9]{2}-[0-9]{2})")


def _window(
    report: OutcomeCandidate | SecondaryCandidate, delivery_date: date
) -> tuple[date | None, date | None]:
    try:
        if isinstance(report, SecondaryCandidate):
            if report.window_days < 0:
                raise ValueError("negative window")
            return delivery_date, delivery_date + timedelta(days=report.window_days)
        definition = report.measurement_definition or ""
        windows = set(_REPORT_WINDOW.findall(definition))
        if len(windows) > 1:
            raise ValueError("conflicting windows")
        if windows:
            start, end = map(date.fromisoformat, windows.pop())
            if start <= end:
                return start, end
            raise ValueError("reversed window")
    except (OverflowError, ValueError) as error:
        raise _invalid("A visible report has an invalid measurement window") from error
    return None, None


def _availability(
    report: OutcomeCandidate | SecondaryCandidate, window_end: date | None
) -> Availability:
    outcome = isinstance(report, OutcomeCandidate)
    value = report.count if outcome else report.numerator
    note = (report.measurement_definition or "").casefold() if outcome else ""
    if value is None:
        return Availability.PENDING if report.settles_on is not None else Availability.MISSING_VALUE
    if (window_end is not None and report.reported_on < window_end) or any(
        marker in note for marker in _PARTIAL_NOTES
    ):
        return Availability.PARTIAL_WINDOW
    if report.settles_on is not None or note.startswith("provisional ") or any(
        marker in note for marker in _PROVISIONAL_NOTES
    ):
        return Availability.PROVISIONAL
    if not outcome and (report.denominator is None or report.denominator <= 0):
        return Availability.UNUSABLE_DENOMINATOR
    return Availability.OBSERVED


def _measurement(report: OutcomeCandidate | SecondaryCandidate) -> object:
    if isinstance(report, OutcomeCandidate):
        return report.stage, report.measurement_definition
    return report.window_days


def _select(
    policy: TemporalPolicy, delivery: DeliveryPrimitives, label: str, reports: tuple[Report, ...]
) -> SnapshotSelection[Report]:
    if not reports:
        return SnapshotSelection(label, SelectionState.MISSING, "no_applicable_visible_report")
    ordered = sorted(reports, key=lambda row: (row.reported_on, row.report_id))
    latest_day = ordered[-1].reported_on
    latest = [report for report in ordered if report.reported_on == latest_day]
    superseded = tuple(report.report_id for report in ordered if report.reported_on < latest_day)
    if len(latest) != 1:
        return SnapshotSelection(
            label, SelectionState.AMBIGUOUS, "multiple_visible_reports_at_latest_publication",
            superseded_report_ids=superseded,
            ambiguous_report_ids=tuple(report.report_id for report in latest),
        )
    selected = latest[0]
    settlement = Settlement.NO_EXPECTED_DATE
    if selected.settles_on is not None:
        settlement = (
            Settlement.EXPECTED_BY_CUTOFF if policy.visible(selected.settles_on)
            else Settlement.EXPECTED_AFTER_CUTOFF
        )
    start, end = _window(selected, delivery.delivery_date)
    return SnapshotSelection(
        label, SelectionState.SELECTED, "latest_visible_publication",
        selected=selected,
        superseded_report_ids=superseded,
        availability=_availability(selected, end),
        settlement=settlement,
        window_start=start,
        window_end=end,
        measurement_changed=any(_measurement(row) != _measurement(selected) for row in ordered[:-1]),
    )


def _delivery(row: DeliveryEvidence) -> DeliveryPrimitives:
    return DeliveryPrimitives(
        row.delivery_id, row.scope_id, row.ad_id, row.delivery_date, row.impressions,
        row.clicks, row.interactions, row.video_starts, row.spend_usd,
    )


def select_funnel(policy: TemporalPolicy, delivery: DeliveryPrimitives,
                  candidates: tuple[OutcomeCandidate, ...]) -> tuple[SnapshotSelection[OutcomeCandidate], ...]:
    """Select one report per event and stage without pooling incompatible counts."""
    by_measure = defaultdict(list)
    for candidate in _visible_reports(policy, delivery, candidates, {}):
        by_measure[candidate.event, candidate.stage].append(candidate)
    return tuple(_select(policy, delivery, f"{stage}:{event}", tuple(reports))
                 for (event, stage), reports in sorted(by_measure.items()))


def select_owned(policy: TemporalPolicy, packet: CaseRelationalEvidence) -> SelectedCaseEvidence:
    """Select one visible revision per owned delivery and requested report family."""
    if not isinstance(packet, CaseRelationalEvidence):
        raise _invalid("Expected an owned evidence packet")
    _validate_packet(policy, packet)
    request = policy.context.request
    deliveries = []
    outcome_deliveries: dict[str, str] = {}
    secondary_deliveries: dict[str, str] = {}
    for row in packet.deliveries:
        outcomes = tuple(
            candidate for candidate in _visible_reports(policy, row, row.outcome_candidates, outcome_deliveries)
            if candidate.event == request.success_event and candidate.stage == "outcome"
        )
        secondary = tuple(
            candidate for candidate in _visible_reports(policy, row, row.secondary_candidates, secondary_deliveries)
            if candidate.metric == request.secondary_metric
        )
        deliveries.append(DeliverySnapshots(
            _delivery(row),
            _select(policy, row, request.success_event, outcomes),
            _select(policy, row, request.secondary_metric, secondary),
        ))
    return SelectedCaseEvidence(packet.context, packet.scopes, packet.ads, tuple(deliveries))


def select_peers(policy: TemporalPolicy, packet: PeerEvidence) -> SelectedPeerEvidence:
    """Select revisions within each peer event or metric series before comparison."""
    if not isinstance(packet, PeerEvidence):
        raise _invalid("Expected a detached peer evidence packet")
    _validate_packet(policy, packet)
    deliveries = []
    outcome_deliveries: dict[str, str] = {}
    secondary_deliveries: dict[str, str] = {}
    for row in packet.deliveries:
        outcomes: dict[str, list[OutcomeCandidate]] = defaultdict(list)
        secondary: dict[str, list[SecondaryCandidate]] = defaultdict(list)
        for outcome in _visible_reports(policy, row, row.outcome_candidates, outcome_deliveries):
            outcomes[outcome.event].append(outcome)
        for metric in _visible_reports(policy, row, row.secondary_candidates, secondary_deliveries):
            secondary[metric.metric].append(metric)
        deliveries.append(PeerDeliverySnapshots(
            _delivery(row),
            tuple(_select(policy, row, label, tuple(reports)) for label, reports in sorted(outcomes.items())),
            tuple(_select(policy, row, label, tuple(reports)) for label, reports in sorted(secondary.items())),
        ))
    return SelectedPeerEvidence(packet.context, packet.scopes, packet.ads, tuple(deliveries))
