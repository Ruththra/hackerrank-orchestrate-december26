"""Case-bound deterministic evidence tools and replayable operational traces."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from functools import cached_property
from hashlib import sha256
import re
from time import perf_counter_ns
from types import MappingProxyType
from typing import Generic, TypeVar

from .comparisons import ArmRole, Assignment, ComparisonEvidence, ComparisonReader
from .constraints import ConstraintPacket, ConstraintReader
from .decision import CaseMetrics, CohortMetrics, MetricComparison, MetricState, calculate_case
from .evidence import Dataset, EvidenceError, EvidenceReader
from .guardrails import Guardrail, MetricView, PlacementValidation, validate_case
from .media import AssetStatus, CreativeEvidence, MediaReader
from .provenance import SourceRef, brief_ref, delivery_refs, exact_json, request_ref, result_digest
from .relational import AdEvidence, DeliveryPrimitives, RelationalEvidenceReader, ScopeEvidence
from .requests import BriefField, CaseContext, CaseRegistry
from .temporal import (
    DeliverySnapshots, PeerDeliverySnapshots, SelectedCaseEvidence, SelectedPeerEvidence, TemporalPolicy,
    select_funnel, select_owned, select_peers,
)


SCHEMA_VERSION = "1.0"
_MAX_PAGE_SIZE = 32
_MAX_OFFSET = 10_000
_MAX_RESULT_BYTES = 256 * 1024


class ToolName(StrEnum):
    REQUEST = "get_request"
    OWNED = "get_owned_performance"
    PEERS = "get_peer_evidence"
    SNAPSHOTS = "get_selected_snapshots"
    METRICS = "calculate_metrics"
    GUARDRAILS = "validate_guardrails"
    CONSTRAINTS = "get_constraints"
    COMPARISONS = "get_comparisons"
    CREATIVE = "get_creative"
    SEGMENTS = "get_video_segments"


class ErrorCode(StrEnum):
    UNKNOWN_TOOL = "unknown_tool"
    INVALID_ARGUMENTS = "invalid_arguments"
    OUTSIDE_CASE = "outside_case"
    UNAUTHORIZED_HORIZON = "unauthorized_horizon"
    RESPONSE_TOO_LARGE = "response_too_large"
    SOURCE_ERROR = "source_error"


@dataclass(frozen=True)
class ToolError:
    code: ErrorCode
    message: str
    source_code: str | None = None


class _Rejected(Exception):
    def __init__(self, code: ErrorCode, message: str) -> None:
        self.error = ToolError(code, message)


@dataclass(frozen=True)
class CaseIdentity:
    case_id: str
    campaign_id: str
    as_of: date
    release_id: str | None


@dataclass(frozen=True)
class PageInfo:
    offset: int
    total: int
    next_offset: int | None


@dataclass(frozen=True)
class PlacementMetrics:
    scope_id: str
    ad_id: str
    performance: CohortMetrics


@dataclass(frozen=True)
class PlacementGuardrails:
    scope_id: str
    ad_id: str
    validation: PlacementValidation


@dataclass(frozen=True)
class DeliveredAd:
    delivery: DeliveryPrimitives
    scope: ScopeEvidence
    ad: AdEvidence


@dataclass(frozen=True)
class PeerObservation:
    scope: ScopeEvidence
    ad: AdEvidence
    snapshots: PeerDeliverySnapshots


@dataclass(frozen=True)
class RequestData:
    request_fields: Mapping[str, str]
    remaining_budget_usd: Decimal
    total_campaign_budget_usd: Decimal
    testing_allowance_usd: Decimal
    brief_fields: Mapping[str, BriefField]
    brief_text: str


@dataclass(frozen=True)
class ArmSummary:
    arm_id: str
    role: ArmRole | None
    assignments: tuple[Assignment, ...]
    primary: MetricView | None
    secondary: Guardrail | None
    issues: tuple[str, ...]
    primitives: Mapping[str, int | Decimal | None]


@dataclass(frozen=True)
class ComparisonSummary:
    comparison_id: str
    arms: tuple[ArmSummary, ...]
    issues: tuple[str, ...]
    exposure_basis: str | None
    primary_difference: MetricComparison | None
    secondary_difference: MetricComparison | None


ResultData = TypeVar("ResultData")


@dataclass(frozen=True)
class ToolResult(Generic[ResultData]):
    schema_version: str
    case: CaseIdentity
    tool: ToolName | None
    arguments: Mapping[str, int | str]
    data: ResultData | None = None
    sources: tuple[SourceRef, ...] = ()
    page: PageInfo | None = None
    error: ToolError | None = None

    def to_json(self) -> str:
        return exact_json(self)


@dataclass(frozen=True)
class ToolTrace:
    schema_version: str
    call_id: int
    case: CaseIdentity
    tool: ToolName | None
    arguments: Mapping[str, int | str]
    status: str
    error: ToolError | None
    sources: tuple[SourceRef, ...]
    result_sha256: str
    elapsed_ns: int
    replayable: bool

    def to_json(self) -> str:
        return exact_json(self)


@dataclass(frozen=True)
class _Item:
    data: object
    sources: tuple[SourceRef, ...] = ()


@dataclass(frozen=True)
class _Collection:
    items: tuple[_Item, ...]
    metadata: object | None = None
    sources: tuple[SourceRef, ...] = ()


@dataclass(frozen=True)
class CollectionData:
    items: tuple[object, ...]
    metadata: object | None = None


_FILTERS = {
    ToolName.OWNED: ("delivery_id",),
    ToolName.PEERS: ("delivery_id",),
    ToolName.SNAPSHOTS: ("delivery_id", "view"),
    ToolName.METRICS: ("scope_id", "ad_id"),
    ToolName.GUARDRAILS: ("scope_id", "ad_id"),
    ToolName.CONSTRAINTS: ("scope_id", "ad_id", "rollout_on"),
    ToolName.COMPARISONS: ("comparison_id",),
    ToolName.CREATIVE: ("ad_id", "delivery_id", "inventory"),
    ToolName.SEGMENTS: ("delivery_id",),
}
_ID = {
    "scope_id": re.compile(r"scope_[0-9]{1,12}"),
    "ad_id": re.compile(r"ad_[0-9]{1,12}"),
    "delivery_id": re.compile(r"delivery_[0-9]{1,12}"),
    "comparison_id": re.compile(r"ab-test_[0-9]{1,12}"),
}


def _sources(sources) -> tuple[SourceRef, ...]:
    return tuple(dict.fromkeys(sources))


def _selected_refs(snapshot: DeliverySnapshots | PeerDeliverySnapshots) -> tuple[SourceRef, ...]:
    refs = list(delivery_refs(snapshot.delivery))
    families = (
        (snapshot.outcomes, snapshot.secondary) if isinstance(snapshot, PeerDeliverySnapshots)
        else ((snapshot.outcome,), (snapshot.secondary,))
    )
    for family, selections in zip(("outcome_reports", "secondary_reports"), families, strict=True):
        for selection in selections:
            if selection.selected:
                refs.append(SourceRef(family, (selection.selected.report_id,), "Selected report snapshot",
                                      selection.selected.reported_on))
    return tuple(refs)


def _financial_refs(context: CaseContext, performance: CohortMetrics) -> tuple[SourceRef, ...]:
    term = performance.financial.terms
    if term is None:
        return ()
    if term.source_id.endswith(":question"):
        return (replace(request_ref(context, "question"), published_on=term.reported_on,
                        detail="Selected signed contribution terms"),)
    return (request_ref(context, "outcome_value_usd"), request_ref(context, "incentive_cost_usd"))


def _matches(args: Mapping[str, int | str], **keys: str) -> bool:
    return all(key not in args or args[key] == value for key, value in keys.items())


def _asset_refs(creative: CreativeEvidence) -> tuple[SourceRef, ...]:
    return tuple(
        SourceRef("media", (asset.relative_path, creative.ad_id, str(asset.order)),
                  "Registered media attachment", sha256=asset.sha256)
        for asset in creative.assets if asset.status is AssetStatus.AVAILABLE
    )


class EvidenceTools:
    """Own run-scoped readers. Only the host can bind a validated case or rollout date."""

    def __init__(self, dataset: Dataset, reader: EvidenceReader, registry: CaseRegistry) -> None:
        self.dataset = dataset
        self.registry = registry
        self.relational = RelationalEvidenceReader(reader, registry)
        self.constraints = ConstraintReader(reader, registry)
        self.comparisons = ComparisonReader(reader, registry)
        self.media = MediaReader(dataset, reader, registry)
        self._trace: list[ToolTrace] = []

    @property
    def traces(self) -> tuple[ToolTrace, ...]:
        return tuple(self._trace)

    def bind(self, context: CaseContext, *, authorized_rollout_on: date | None = None) -> "CaseTools":
        if not isinstance(context, CaseContext) or self.registry.case(context.request.case_id) is not context:
            raise ValueError("Expected a validated case from this run")
        if authorized_rollout_on is not None and (
            type(authorized_rollout_on) is not date or authorized_rollout_on < context.request.as_of
        ):
            raise ValueError("Expected a host-authorized rollout date on or after the evidence cutoff")
        return CaseTools(self, context, authorized_rollout_on)


class CaseTools:
    def __init__(self, run: EvidenceTools, context: CaseContext, rollout_on: date | None) -> None:
        request = context.request
        self.case = CaseIdentity(request.case_id, request.campaign_id, request.as_of, run.dataset.release_id)
        self._run = run
        self._context = context
        self._rollout_on = rollout_on
        self._trace: list[ToolTrace] = []
        self._handlers = {
            ToolName.REQUEST: self._request,
            ToolName.OWNED: self._owned_performance,
            ToolName.PEERS: self._peer_performance,
            ToolName.SNAPSHOTS: self._snapshots,
            ToolName.METRICS: self._metrics,
            ToolName.GUARDRAILS: self._guardrails,
            ToolName.CONSTRAINTS: self._constraints,
            ToolName.COMPARISONS: self._comparisons,
            ToolName.CREATIVE: self._creative,
            ToolName.SEGMENTS: self._segments,
        }

    @property
    def traces(self) -> tuple[ToolTrace, ...]:
        return tuple(self._trace)

    @cached_property
    def _owned(self) -> SelectedCaseEvidence:
        return select_owned(TemporalPolicy(self._context), self._run.relational.owned(self._context))

    @cached_property
    def _peers(self) -> SelectedPeerEvidence:
        return select_peers(TemporalPolicy(self._context), self._run.relational.peers(self._context))

    @cached_property
    def _calculated(self) -> CaseMetrics:
        return calculate_case(self._owned)

    @cached_property
    def _by_delivery(self) -> dict[str, DeliverySnapshots]:
        return {row.delivery.delivery_id: row for row in self._owned.deliveries}

    @cached_property
    def _validated(self) -> dict[tuple[str, str], PlacementValidation]:
        return validate_case(self._owned, self._calculated)

    @cached_property
    def _visible_constraints(self) -> ConstraintPacket:
        return self._run.constraints.retrieve(self._owned, self._calculated)

    @cached_property
    def _dated_constraints(self) -> ConstraintPacket:
        return self._run.constraints.retrieve(self._owned, self._calculated, rollout_on=self._rollout_on)

    def constraint_packet(self) -> ConstraintPacket:
        """Return the full typed packet to a host service for this binding."""
        return self._dated_constraints if self._rollout_on is not None else self._visible_constraints

    def comparison_evidence(self) -> tuple[ComparisonEvidence, ...]:
        """Return cutoff-visible comparison assignments and verified arm cohorts to the host."""
        return self._run.comparisons.retrieve(self._owned)

    def owned_catalog(self):
        """Return campaign catalog evidence for this case's cutoff-visible deliveries."""
        delivered = {row.delivery.ad_id for row in self._owned.deliveries}
        return tuple(ad for ad in self._owned.ads if ad.ad_id in delivered)

    def owned_creative(self, ad_id: str, *, delivery_id: str | None = None) -> CreativeEvidence:
        """Resolve the exact delivered asset and its registered intrinsic observations."""
        return self._run.media.creative(self._owned, ad_id, delivery_id=delivery_id)

    def owned_segments(self, delivery_id: str):
        return self._run.media.segments(self._owned, delivery_id=delivery_id)

    def inspection_input(self, delivery_id: str, asset_order: int, *, window=None, inventory="owned"):
        from .services import InspectionInput, Placement

        selected = self._owned if inventory == "owned" else self._peers
        snapshot = (self._by_delivery.get(delivery_id) if inventory == "owned" else
                    next((row for row in selected.deliveries if row.delivery.delivery_id == delivery_id), None))
        if snapshot is None:
            raise ValueError("inspection_requires_scoped_delivery")
        delivery = snapshot.delivery
        creative = self._run.media.creative(selected, delivery.ad_id, delivery_id=delivery_id)
        source = self._run.media.inspection_source(
            selected, delivery.ad_id, asset_order, window=window, delivery_id=delivery_id,
        )
        return InspectionInput(self._context, Placement(delivery.scope_id, delivery.ad_id), delivery_id,
                               creative.assets[asset_order - 1], source, window, inventory)

    def _arguments(self, tool: ToolName, arguments: Mapping[str, object] | None) -> dict[str, int | str]:
        if arguments is None:
            arguments = {}
        allowed = set(_FILTERS.get(tool, ()))
        if tool in _FILTERS and tool is not ToolName.CREATIVE:
            allowed.update(("offset", "limit"))
        if not isinstance(arguments, Mapping) or set(arguments) - allowed:
            raise _Rejected(ErrorCode.INVALID_ARGUMENTS, "Unexpected tool argument")
        args: dict[str, int | str] = {}
        for key, value in arguments.items():
            if key in _ID:
                if type(value) is not str or not _ID[key].fullmatch(value):
                    raise _Rejected(ErrorCode.INVALID_ARGUMENTS, f"Invalid {key}")
            elif key in ("offset", "limit"):
                low, high = (0, _MAX_OFFSET) if key == "offset" else (1, _MAX_PAGE_SIZE)
                if type(value) is not int or not low <= value <= high:
                    raise _Rejected(ErrorCode.INVALID_ARGUMENTS, f"Invalid {key}")
            elif key == "inventory":
                if type(value) is not str or value not in ("owned", "peer"):
                    raise _Rejected(ErrorCode.INVALID_ARGUMENTS, "Invalid inventory")
            elif key == "view":
                if value != "funnel" or "delivery_id" not in arguments:
                    raise _Rejected(ErrorCode.INVALID_ARGUMENTS, "Funnel view requires a delivery identity")
            elif key == "rollout_on":
                if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                    raise _Rejected(ErrorCode.INVALID_ARGUMENTS, "Expected an ISO rollout date")
                try:
                    rollout = date.fromisoformat(value)
                except ValueError:
                    raise _Rejected(ErrorCode.INVALID_ARGUMENTS, "Expected a calendar rollout date") from None
                if rollout != self._rollout_on:
                    raise _Rejected(ErrorCode.UNAUTHORIZED_HORIZON, "Rollout date has no authorization for this case")
            args[key] = value
        if tool is ToolName.CREATIVE:
            if "ad_id" not in args:
                raise _Rejected(ErrorCode.INVALID_ARGUMENTS, "Creative requires an advertisement identity")
            args.setdefault("inventory", "owned")
        elif tool in _FILTERS:
            args.setdefault("offset", 0)
            args.setdefault("limit", _MAX_PAGE_SIZE)
        return args

    def call(self, name: str | ToolName, arguments: Mapping[str, object] | None = None) -> ToolResult:
        started = perf_counter_ns()
        accepted = MappingProxyType({})
        tool = None
        replayable = False
        serialized = None
        try:
            try:
                tool = ToolName(name) if isinstance(name, str) else None
            except ValueError:
                pass
            if tool is None:
                raise _Rejected(ErrorCode.UNKNOWN_TOOL, "Unknown evidence tool")
            accepted = MappingProxyType(self._arguments(tool, arguments))
            replayable = True
            output = self._handlers[tool](accepted)
            if isinstance(output, _Collection):
                payload, sources, page = self._page(output, accepted)
            else:
                payload, sources, page = output.data, output.sources, None
            result = ToolResult(SCHEMA_VERSION, self.case, tool, accepted, payload, sources, page)
            payload_json = result.to_json()
            if len(payload_json) > _MAX_RESULT_BYTES:
                raise _Rejected(ErrorCode.RESPONSE_TOO_LARGE, "Result exceeds the evidence byte limit")
            serialized = payload_json
        except _Rejected as error:
            result = ToolResult(SCHEMA_VERSION, self.case, tool, accepted, error=error.error)
        except EvidenceError as error:
            result = ToolResult(SCHEMA_VERSION, self.case, tool, accepted, error=ToolError(
                ErrorCode.SOURCE_ERROR, "Registered evidence could not be read or validated", error.code.value,
            ))
        except (ValueError, TypeError):
            result = ToolResult(SCHEMA_VERSION, self.case, tool, accepted, error=ToolError(
                ErrorCode.SOURCE_ERROR, "Evidence did not satisfy the typed result contract",
            ))
        trace = ToolTrace(
            SCHEMA_VERSION, len(self._run._trace) + 1, self.case, tool, accepted,
            "error" if result.error else "ok", result.error, result.sources,
            sha256(serialized.encode("ascii")).hexdigest() if serialized else result_digest(result),
            perf_counter_ns() - started, replayable,
        )
        self._trace.append(trace)
        self._run._trace.append(trace)
        return result

    @staticmethod
    def _page(output: _Collection, args: Mapping[str, int | str]) -> tuple[CollectionData, tuple[SourceRef, ...], PageInfo]:
        offset, limit = args["offset"], args["limit"]
        total = len(output.items)
        selected = output.items[offset:offset + limit]
        page = PageInfo(offset, total, offset + len(selected) if offset + len(selected) < total else None)
        return CollectionData(tuple(item.data for item in selected), output.metadata), _sources((
            *output.sources, *(ref for item in selected for ref in item.sources),
        )), page

    def _request(self, args) -> _Item:
        brief = self._context.requirements
        data = RequestData(self._context.request.raw_values, self._context.budget_usd, brief.total_budget_usd,
                           brief.testing_allowance_usd, brief.fields, brief.raw_text)
        return _Item(data, tuple(
            request_ref(self._context, field) for field in self._context.request.raw_values
        ) + tuple(brief_ref(self._context, label) for label in self._context.requirements.fields))

    def _owned_performance(self, args) -> _Collection:
        return self._deliveries(self._owned, args)

    def _peer_performance(self, args) -> _Collection:
        scopes = {scope.scope_id: scope for scope in self._peers.scopes}
        ads = {ad.ad_id: ad for ad in self._peers.ads}
        items = tuple(_Item(PeerObservation(scopes[row.delivery.scope_id], ads[row.delivery.ad_id], row),
                            _selected_refs(row)) for row in self._peers.deliveries
                      if _matches(args, delivery_id=row.delivery.delivery_id))
        self._require_match(items, args, "delivery_id")
        return _Collection(items, {"inventory": "detached_peer", "comparison_status": self._peers.comparison_status})

    def _deliveries(self, evidence, args) -> _Collection:
        scopes = {scope.scope_id: scope for scope in evidence.scopes}
        ads = {ad.ad_id: ad for ad in evidence.ads}
        items = tuple(_Item(DeliveredAd(row.delivery, scopes[row.delivery.scope_id], ads[row.delivery.ad_id]),
                            delivery_refs(row.delivery))
                      for row in evidence.deliveries if _matches(args, delivery_id=row.delivery.delivery_id))
        self._require_match(items, args, "delivery_id")
        label = "owned" if isinstance(evidence, SelectedCaseEvidence) else "detached_peer"
        return _Collection(items, {"inventory": label})

    @staticmethod
    def _require_match(items, args, *keys) -> None:
        if not items and any(key in args for key in keys):
            raise _Rejected(ErrorCode.OUTSIDE_CASE, "Identifier is outside the visible case evidence")

    def _snapshots(self, args) -> _Collection:
        if args.get("view") == "funnel":
            row = self._by_delivery.get(args["delivery_id"])
            if row is None:
                raise _Rejected(ErrorCode.OUTSIDE_CASE, "Funnel requires a case-owned visible delivery")
            candidates = self._run.relational.funnel(self._context, row.delivery)
            snapshots = select_funnel(TemporalPolicy(self._context), row.delivery, candidates)
            return _Collection(tuple(_Item(snapshot, (
                SourceRef("outcome_reports", (snapshot.selected.report_id,), "Selected funnel report",
                          snapshot.selected.reported_on),
            ) if snapshot.selected else ()) for snapshot in snapshots), {
                "delivery": row.delivery, "qualifying_event": self._context.request.success_event,
            }, delivery_refs(row.delivery))
        items = tuple(_Item(row, _selected_refs(row)) for row in self._owned.deliveries
                      if _matches(args, delivery_id=row.delivery.delivery_id))
        self._require_match(items, args, "delivery_id")
        return _Collection(items)

    def _performance_refs(self, performance: CohortMetrics) -> tuple[SourceRef, ...]:
        ids = performance.primary.coverage.all_delivery_ids
        return _sources((
            *(ref for identifier in ids for ref in _selected_refs(self._by_delivery[identifier])),
            request_ref(self._context, "objective"), request_ref(self._context, "success_event"),
            brief_ref(self._context, "Qualifying outcome"), *_financial_refs(self._context, performance),
        ))

    def _metrics(self, args) -> _Collection:
        items = tuple(_Item(PlacementMetrics(scope, ad, data), self._performance_refs(data))
                      for (scope, ad), data in self._calculated.placements.items()
                      if _matches(args, scope_id=scope, ad_id=ad))
        self._require_match(items, args, "scope_id", "ad_id")
        return _Collection(items, {"historical_spend_usd": self._calculated.historical_spend_usd}, tuple(
            delivery_refs(row.delivery)[-1] for row in self._owned.deliveries
        ))

    def _guardrails(self, args) -> _Collection:
        items = tuple(
            _Item(PlacementGuardrails(scope, ad, validation),
                  self._performance_refs(self._calculated.placements[scope, ad]) + self._guardrail_sources(validation))
            for (scope, ad), validation in self._validated.items() if _matches(args, scope_id=scope, ad_id=ad)
        )
        self._require_match(items, args, "scope_id", "ad_id")
        return _Collection(items)

    def _guardrail_sources(self, validation: PlacementValidation) -> tuple[SourceRef, ...]:
        refs = tuple(request_ref(self._context, name)
                     for name in ("secondary_metric", "secondary_operator", "secondary_limit_pct"))
        if validation.minimum_outcomes or validation.signed_audit:
            refs += (request_ref(self._context, "question"),)
        return refs

    def _constraints(self, args) -> _Collection:
        packet = self._dated_constraints if "rollout_on" in args else self._visible_constraints
        items = []
        for placement in packet.placements:
            scope_id, ad_id = placement.scope.scope_id, placement.ad_id
            if not _matches(args, scope_id=scope_id, ad_id=ad_id):
                continue
            refs = [
                SourceRef("case_scopes", (scope_id,), "Scope eligibility and ceiling"),
                SourceRef("ads", (ad_id,), "Owned placement advertisement"),
            ]
            for version in placement.ad_limit.versions:
                detail = "Selected rollout limit" if version is placement.ad_limit.selected else "Visible limit version"
                refs.append(SourceRef("ad_limits", (version.source.source_id,), detail, version.reported_on))
            if placement.historical:
                refs.extend(self._performance_refs(placement.historical))
            if placement.validation:
                refs.extend(self._guardrail_sources(placement.validation))
            # Shared records and case rules are carried once in the collection metadata.
            compact = replace(placement, shared_caps=(), historical=None, validation=None)
            items.append(_Item(compact, tuple(refs)))
        self._require_match(items, args, "scope_id", "ad_id")
        refs = [
            request_ref(self._context, "budget_usd"), brief_ref(self._context, "Testing allowance"),
            request_ref(self._context, "question"),
        ]
        refs.extend(SourceRef("case_scopes", (s.scope_id,), "Case eligibility scope") for s in packet.scopes)
        if any(p.reservations for p in packet.placements):
            refs.append(request_ref(self._context, "incentive_cost_usd"))
        visible_quotes = packet.testing_quotes
        refs.extend(SourceRef("ad_limits", (q.limit.source.source_id,), "Visible signed test quote", q.limit.reported_on)
                    for q in visible_quotes if q.limit)
        metadata = {
            "remaining_budget_usd": packet.remaining_budget_usd,
            "testing_allowance_usd": packet.testing_allowance_usd,
            "rollout_on": packet.rollout_on,
            "shared_caps": packet.shared_caps, "portfolio": packet.portfolio, "fixed_options": packet.fixed_options,
            "scopes": packet.scopes, "testing_quotes": visible_quotes, "restrictions": packet.restrictions,
        }
        return _Collection(tuple(items), metadata, tuple(refs))

    def _comparisons(self, args) -> _Collection:
        comparisons = self._run.comparisons.retrieve(self._owned, comparison_id=args.get("comparison_id"))
        self._require_match(comparisons, args, "comparison_id")
        items = []
        for comparison in comparisons:
            refs = []
            arms = []
            for arm in comparison.arms:
                refs.extend(SourceRef("ab_tests", a.identity, "Visible comparison assignment", a.reported_on)
                            for a in arm.assignments)
                if arm.performance is not None:
                    refs.extend(self._performance_refs(arm.performance))
                else:
                    refs.extend(ref for row in arm.deliveries for ref in _selected_refs(row))
                primitives = {}
                if arm.performance is not None:
                    metrics = arm.performance.metrics
                    confirmed_outcomes = metrics["max_confirmed_outcomes"]
                    primitives = {
                        name: metrics[name].value if metrics[name].state is MetricState.AVAILABLE else None
                        for name in ("secondary_numerator", "secondary_denominator")
                    }
                    primitives["qualifying_outcomes"] = (
                        confirmed_outcomes.value if confirmed_outcomes.state is MetricState.AVAILABLE else None
                    )
                    primitives["outcome_spend_usd"] = (
                        confirmed_outcomes.coverage.included_spend_usd
                        if confirmed_outcomes.state is MetricState.AVAILABLE else None
                    )
                arms.append(ArmSummary(arm.arm_id, arm.role, arm.assignments, arm.primary, arm.secondary, arm.issues,
                                       MappingProxyType(primitives)))
            refs.extend(request_ref(self._context, field) for field in
                        ("secondary_metric", "secondary_operator", "secondary_limit_pct"))
            items.append(_Item(
                ComparisonSummary(comparison.comparison_id, tuple(arms), comparison.issues, comparison.exposure_basis,
                                  comparison.primary_difference, comparison.secondary_difference),
                _sources(refs),
            ))
        return _Collection(tuple(items))

    def _creative(self, args) -> _Item:
        owned = args["inventory"] == "owned"
        evidence = self._owned if owned else self._peers
        rows = tuple(row for row in evidence.deliveries
                     if _matches(args, delivery_id=row.delivery.delivery_id, ad_id=row.delivery.ad_id))
        if not rows:
            raise _Rejected(ErrorCode.OUTSIDE_CASE, "Creative is outside the visible delivery set")
        constraints = None
        clearance_issue = None
        if owned:
            try:
                constraints = self._visible_constraints
            except EvidenceError as error:
                clearance_issue = error.code.value
        item = self._run.media.creative(
            evidence, args["ad_id"], delivery_id=args.get("delivery_id"),
            constraints=constraints,
        )
        if clearance_issue:
            item = replace(item, clearance_issue=clearance_issue)
        refs = [ref for row in rows for ref in delivery_refs(row.delivery)]
        refs.extend(_asset_refs(item))
        refs.extend(SourceRef("ad_limits", (version.source.source_id,), "Visible creative clearance terms",
                              version.reported_on)
                    for delivery in item.deliveries for version in delivery.dated_clearance_records)
        if item.request_conditions:
            refs.append(request_ref(self._context, "question"))
        return _Item(item, _sources(refs))

    def _segments(self, args) -> _Collection:
        identifier = args.get("delivery_id")
        if identifier is not None and identifier not in self._by_delivery:
            raise _Rejected(ErrorCode.OUTSIDE_CASE, "Delivery is outside the visible case")
        rows = self._run.media.segments(self._owned, delivery_id=identifier)
        items = []
        for segment in rows:
            refs = list(delivery_refs(self._by_delivery[segment.delivery_id].delivery))
            refs.append(SourceRef("video_segment_metrics", (segment.report_id,), "Measured playback interval",
                                  segment.reported_on))
            asset = segment.asset
            if asset and asset.status is AssetStatus.AVAILABLE:
                refs.append(SourceRef("media", (asset.relative_path, asset.ad_id, str(asset.order)),
                                      "Original video for the interval", sha256=asset.sha256))
                segment = replace(segment, asset=replace(asset, observations=()))
            items.append(_Item(segment, tuple(refs)))
        return _Collection(tuple(items))
