"""Case-owned inventory and contractual inputs for later allocation."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
import re

from .constraint_terms import (
    FixedOption, PortfolioRule, QuoteIngredients, TermSource, fixed_options, portfolio_rule, quotes,
)
from .decision import CaseMetrics, CohortMetrics
from .evidence import Database, EvidenceError, EvidenceErrorCode, EvidenceReader
from .finances import FinancialTerms, reservation_terms
from .guardrails import PlacementValidation, request_source, required_confirmed_outcomes, validate_case
from .relational import ScopeEvidence, _count, _day, _integrity, _usd
from .requests import CaseContext, CaseRegistry
from .temporal import LimitState, LimitTiming, SelectedCaseEvidence, TemporalPolicy


class Eligibility(StrEnum):
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    UNRESOLVED = "unresolved"


class LimitResolution(StrEnum):
    ABSENT = "absent"
    HORIZON_UNRESOLVED = "horizon_unresolved"
    SELECTED = "selected"
    FUTURE_ONLY = "future_only"
    EXPIRED = "expired"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class Capacity:
    remaining: int
    unit: str | None
    effective_on: date
    effective_through: date | None


@dataclass(frozen=True)
class LimitVersion:
    source: TermSource
    max_spend_usd: Decimal | None
    capacity: Capacity | None
    timing: LimitTiming
    effective_on: date
    reported_on: date
    effective_through: date | None = None
    future_at_cutoff: bool = False


@dataclass(frozen=True)
class LimitSelection:
    resolution: LimitResolution
    versions: tuple[LimitVersion, ...]
    selected: LimitVersion | None = None
    precedence_sources: tuple[str, ...] = ()

    @property
    def future_effective(self) -> tuple[LimitVersion, ...]:
        return tuple(v for v in self.versions if v.timing.state is LimitState.FUTURE_EFFECTIVE)

    @property
    def future_at_cutoff(self) -> tuple[LimitVersion, ...]:
        return tuple(v for v in self.versions if v.future_at_cutoff)


@dataclass(frozen=True)
class Restriction:
    kind: str
    source: TermSource
    amount_usd: Decimal | None = None
    minimum_outcomes: int | None = None


@dataclass(frozen=True)
class SharedCap:
    members: tuple[tuple[str, str], ...]
    membership_source: TermSource
    limit: LimitSelection


@dataclass(frozen=True)
class ReservationQuote:
    terms: FinancialTerms
    limit: LimitVersion
    selected_for_rollout: bool
    exclusive_group: str | None
    selection_source: TermSource | None
    maximum_purchases: int = 1
    proratable: bool = False


@dataclass(frozen=True)
class FixedBooking:
    price_usd: Decimal
    limit: LimitVersion
    selected_for_rollout: bool
    capacity_included: bool = True
    maximum_purchases: int = 1
    proratable: bool = False


@dataclass(frozen=True)
class TestingQuote:
    ingredients: QuoteIngredients
    placement_key: tuple[str, str] | None = None
    limit: LimitVersion | None = None
    selected_placement_terms: bool = False


@dataclass(frozen=True)
class PlacementConstraint:
    case_id: str
    scope: ScopeEvidence
    ad_id: str
    eligibility: Eligibility
    reasons: tuple[str, ...]
    source_ids: tuple[str, ...]
    ad_limit: LimitSelection
    shared_caps: tuple[SharedCap, ...]
    reservations: tuple[ReservationQuote, ...]
    fixed_bookings: tuple[FixedBooking, ...]
    restrictions: tuple[Restriction, ...]
    historical: CohortMetrics | None
    validation: PlacementValidation | None

    @property
    def local_ceiling_usd(self) -> Decimal | None:
        selected = self.ad_limit.selected
        ceilings = tuple(value for value in (
            self.scope.max_spend_usd, selected.max_spend_usd if selected else None
        ) if value is not None)
        return min(ceilings) if ceilings else None


@dataclass(frozen=True)
class ConstraintPacket:
    context: CaseContext
    rollout_on: date | None
    remaining_budget_usd: Decimal
    budget_source: TermSource
    testing_allowance_usd: Decimal
    testing_allowance_source: TermSource
    scopes: tuple[ScopeEvidence, ...]
    placements: tuple[PlacementConstraint, ...]
    shared_caps: tuple[SharedCap, ...]
    fixed_options: tuple[FixedOption, ...]
    portfolio: PortfolioRule | None
    testing_quotes: tuple[TestingQuote, ...]
    restrictions: tuple[Restriction, ...]


_LIMITS = """
    SELECT l.limit_id, l.scope_id, l.ad_id, l.max_spend_usd, l.remaining_capacity,
           l.reported_on, l.effective_on, l.reason
    FROM ad_limits.ad_limits AS l
    JOIN case_scopes.case_scopes AS s ON s.scope_id = l.scope_id AND s.case_id = :case_id
    JOIN main.ads AS a ON a.ad_id = l.ad_id
    WHERE a.campaign_id = :campaign_id AND a.ad_source = 'campaign'
      AND l.reported_on <= :as_of
    ORDER BY l.scope_id, l.ad_id, l.effective_on DESC, l.reported_on DESC, l.limit_id
"""
_EXPIRY = re.compile(r"(?:expires on|effective through|valid through) (\d{4}-\d{2}-\d{2})", re.I)
_CAPACITY = re.compile(r"capacity of (\d+) (qualifying outcomes|eligible recipients|units)\b", re.I)
_SHARED_MEMBERS = re.compile(r"shared cap covers (ad_\d+) and (ad_\d+) together\.", re.I)
_SHARED_VERSION = re.compile(
    r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)\.", re.I
)
_FIXED_PRICE = re.compile(
    r"Signed indivisible booking for the next flight: \$(\d+(?:\.\d+)?) total, one market and ad\. "
    r"This is the full block price, not a per-arm test fee\. Capacity is already included in the quote\. "
    r"No partial placement\.", re.I
)
_APPROVAL = re.compile(r"Placement approval requires [^.]+\.", re.I)
_TEST_APPROVAL = re.compile(r"The test is awaiting approval\.", re.I)
_SPEND_FLOOR = re.compile(r"(?:minimum spend (?:of|is)|spend at least) \$(\d+(?:\.\d+)?)\b[^.]*\.", re.I)
_EXCLUSIVE_RESERVATIONS = re.compile(r"(?:The )?(?:two )?reservations are full-budget alternatives\. Use at most one", re.I)
_PROVISIONAL = re.compile(r"\b(?:provisional|unsigned|pending|working draft|preliminary)\b", re.I)
_CLOSED = re.compile(r"\b(?:sold out|inventory (?:is )?(?:closed|exhausted|unavailable)|no (?:inventory|capacity))\b", re.I)
_CONDITIONAL = re.compile(
    r"\b(?:only cleared|only approved|subject to|awaiting approval|paused|excluded)\b", re.I
)
_LOCAL_ONLY = re.compile(r"\b(?:availability is local|cannot be transferred)\b", re.I)


def select_limit(versions: tuple[LimitVersion, ...], rollout_on: date | None) -> LimitSelection:
    """Resolve effective-day then publication-day precedence and expose equal-ranked terms."""
    versions = tuple(sorted(
        (version for version in versions if version.timing.state is not LimitState.UNPUBLISHED),
        key=lambda version: version.source.source_id,
    ))
    versions = tuple(sorted(versions, key=lambda v: (v.effective_on, v.reported_on), reverse=True))
    if not versions:
        return LimitSelection(LimitResolution.ABSENT, versions)
    if rollout_on is None:
        return LimitSelection(LimitResolution.HORIZON_UNRESOLVED, versions)
    ranked = tuple(v for v in versions if v.effective_on <= rollout_on)
    if not ranked:
        return LimitSelection(LimitResolution.FUTURE_ONLY, versions)
    lead = ranked[0]
    tied = tuple(v for v in ranked if (v.effective_on, v.reported_on) == (lead.effective_on, lead.reported_on))
    sources = tuple(v.source.source_id for v in tied)
    contracts = {(v.max_spend_usd, v.capacity, v.source.text, v.effective_through) for v in tied}
    if len(contracts) > 1 or lead.timing.state is LimitState.CONFLICTING_DATES:
        return LimitSelection(LimitResolution.CONFLICT, versions, precedence_sources=sources)
    if lead.timing.state is LimitState.EXPIRED:
        return LimitSelection(LimitResolution.EXPIRED, versions, precedence_sources=sources)
    return LimitSelection(LimitResolution.SELECTED, versions, lead, sources)


def _version(
    policy: TemporalPolicy, horizon: date | None, source: TermSource,
    amount: Decimal | None, remaining: int | None, reported: date, effective: date,
) -> LimitVersion:
    expiry_match = _EXPIRY.search(source.text)
    expiry = _day(expiry_match[1], Database.AD_LIMITS, source.source_id) if expiry_match else None
    unit_match = _CAPACITY.search(source.text)
    unit = unit_match[2].casefold() if unit_match and int(unit_match[1]) == remaining else None
    capacity = Capacity(remaining, unit, effective, expiry) if remaining is not None else None
    timing = policy.limit_timing(
        reported_on=reported, effective_on=effective, rollout_on=horizon, effective_through=expiry
    )
    return LimitVersion(source, amount, capacity, timing, effective, reported, expiry, effective > policy.cutoff)


def _shared(
    policy: TemporalPolicy, horizon: date | None, source: TermSource, keys: set[tuple[str, str]],
) -> tuple[SharedCap, ...]:
    match = _SHARED_MEMBERS.search(source.text)
    if not match or match[1] == match[2]:
        return ()
    members = tuple(sorted(key for key in keys if key[1] in match.groups()))
    if {key[1] for key in members} != set(match.groups()):
        return ()
    versions = []
    for term in _SHARED_VERSION.finditer(source.text):
        day = _day(term[1], Database.AD_LIMITS, source.source_id)
        if policy.visible(day):
            citation = TermSource(f"{source.source_id}:shared_cap:{term.start()}", term[0], day, day)
            versions.append(_version(policy, horizon, citation, Decimal(term[2]), None, day, day))
    return (SharedCap(members, replace(source, text=match[0]), select_limit(tuple(versions), horizon)),)


def _request_restrictions(source: TermSource) -> tuple[Restriction, ...]:
    return tuple(
        Restriction(kind, replace(source, text=match[0]), Decimal(match[1]) if kind == "minimum_spend" else None)
        for kind, pattern in (
            ("placement_approval", _APPROVAL), ("test_approval", _TEST_APPROVAL), ("minimum_spend", _SPEND_FLOOR),
        )
        for match in pattern.finditer(source.text)
    )


def _eligibility(
    context: CaseContext, scope: ScopeEvidence, limit: LimitSelection,
    shared: tuple[SharedCap, ...], restrictions: tuple[Restriction, ...],
) -> tuple[Eligibility, tuple[str, ...]]:
    selected = limit.selected
    if scope.eligible is False or context.budget_usd == 0 or scope.max_spend_usd == 0:
        reasons = tuple(reason for blocked, reason in (
            (scope.eligible is False, "scope_ineligible"), (context.budget_usd == 0, "case_budget_exhausted"),
            (scope.max_spend_usd == 0, "scope_cap_zero"),
        ) if blocked)
        return Eligibility.INELIGIBLE, reasons
    if selected and (
        selected.max_spend_usd == 0 or (selected.capacity and selected.capacity.remaining == 0)
        or _CLOSED.search(selected.source.text)
    ):
        return Eligibility.INELIGIBLE, tuple(reason for blocked, reason in (
            (selected.max_spend_usd == 0, "ad_cap_zero"),
            (selected.capacity is not None and selected.capacity.remaining == 0, "capacity_exhausted"),
            (_CLOSED.search(selected.source.text), "inventory_closed"),
        ) if blocked)
    if any(group.limit.selected and group.limit.selected.max_spend_usd == 0 for group in shared):
        return Eligibility.INELIGIBLE, ("shared_cap_zero",)
    reasons = []
    if scope.eligible is not True:
        reasons.append("scope_approval_missing")
    if scope.max_spend_usd is None and (selected is None or selected.max_spend_usd is None):
        reasons.append("spend_ceiling_missing")
    if limit.resolution not in (LimitResolution.ABSENT, LimitResolution.SELECTED):
        reasons.append(f"ad_limit_{limit.resolution.value}")
    if any(group.limit.resolution is not LimitResolution.SELECTED for group in shared):
        reasons.append("shared_cap_unresolved")
    if selected and selected.capacity and selected.capacity.unit is None:
        reasons.append("capacity_unit_unknown")
    for kind in ("placement_approval", "provisional_clearance", "conditional_clearance"):
        if any(restriction.kind == kind for restriction in restrictions):
            reasons.append(kind)
    if reasons:
        return Eligibility.UNRESOLVED, tuple(reasons)
    return Eligibility.ELIGIBLE, ("scope_approved_and_spend_ceiling_known",)


class ConstraintReader:
    """Retrieve visible constraints using the same reader and registry as the owned evidence."""

    def __init__(self, reader: EvidenceReader, registry: CaseRegistry) -> None:
        self._reader = reader
        self._registry = registry

    def retrieve(
        self, evidence: SelectedCaseEvidence, metrics: CaseMetrics, *, rollout_on: date | None = None,
    ) -> ConstraintPacket:
        if not isinstance(evidence, SelectedCaseEvidence):
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected owned case evidence")
        context = evidence.context
        request = context.request
        if (self._registry.case(request.case_id) is not context or metrics.context is not context):
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected evidence and metrics from this registry")
        if rollout_on is not None and type(rollout_on) is not date:
            raise ValueError("An authorized rollout horizon must be a calendar date")
        scopes = {scope.scope_id: scope for scope in evidence.scopes}
        if any(scope.case_id != request.case_id for scope in scopes.values()):
            raise _integrity(Database.CASE_SCOPES, "Expected only case-owned scopes")
        ads = {ad.ad_id for ad in evidence.ads
               if ad.ad_source == "campaign" and ad.campaign_id == request.campaign_id}
        historical_keys = {(snap.delivery.scope_id, snap.delivery.ad_id) for snap in evidence.deliveries}
        if historical_keys != set(metrics.placements) or any(
            scope not in scopes or ad not in ads for scope, ad in historical_keys
        ):
            raise _integrity(Database.AD_LIMITS, "Expected case-owned placement keys")
        policy = TemporalPolicy(context)
        rows = self._reader.query(_LIMITS, {
            "case_id": request.case_id, "campaign_id": request.campaign_id, "as_of": policy.cutoff.isoformat(),
        })
        grouped = defaultdict(list)
        for row in rows:
            record = row["limit_id"]
            reported = _day(row["reported_on"], Database.AD_LIMITS, record)
            if not policy.visible(reported):
                continue
            effective = _day(row["effective_on"], Database.AD_LIMITS, record)
            amount = row["max_spend_usd"]
            reason = row["reason"]
            if not isinstance(reason, str):
                raise _integrity(Database.AD_LIMITS, f"Invalid limit reason on {record!r}")
            grouped[row["scope_id"], row["ad_id"]].append(_version(
                policy, rollout_on, TermSource(record, reason, reported, effective),
                _usd(amount, Database.AD_LIMITS, record) if amount is not None else None,
                _count(row, Database.AD_LIMITS, record, "remaining_capacity", nullable=True),
                reported, effective,
            ))
        keys = historical_keys | set(grouped)
        if any(scope not in scopes for scope, _ in keys):
            raise _integrity(Database.CASE_SCOPES, "Constraint scope is missing from selected evidence")
        source = TermSource(request_source(context), request.question)
        shared = _shared(policy, rollout_on, source, keys)
        authored = _request_restrictions(source)
        floor = required_confirmed_outcomes(context)
        if floor is not None:
            authored += (Restriction("minimum_confirmed_outcomes", source, minimum_outcomes=floor),)
        exclusive = _EXCLUSIVE_RESERVATIONS.search(source.text)
        reservation_source = replace(source, text=exclusive[0]) if exclusive else None
        validations = validate_case(evidence, metrics)
        market_ads = defaultdict(list)
        for scope_id, ad_id in sorted(keys):
            if scopes[scope_id].eligible is True:
                market_ads[(scopes[scope_id].region or "").casefold(), ad_id].append(scope_id)
        options = fixed_options(source, {key: ids[0] for key, ids in market_ads.items() if len(ids) == 1})
        testing_quotes = [TestingQuote(ingredient) for ingredient in quotes(source)]
        placements = []
        for key in sorted(keys):
            scope_id, ad_id = key
            scope = scopes[scope_id]
            limit = select_limit(tuple(grouped.get(key, ())), rollout_on)
            relevant = tuple(group for group in shared if key in group.members)
            restrictions = list(authored)
            if limit.selected:
                for kind, pattern in (
                    ("provisional_clearance", _PROVISIONAL), ("conditional_clearance", _CONDITIONAL),
                    ("closed_inventory", _CLOSED), ("local_capacity_only", _LOCAL_ONLY),
                ):
                    if pattern.search(limit.selected.source.text):
                        restrictions.append(Restriction(kind, limit.selected.source))
            reservations = []
            bookings = []
            for version in limit.versions:
                term = reservation_terms(
                    case_id=request.case_id, ad_id=ad_id, source_id=version.source.source_id,
                    source_text=version.source.text, reported_on=version.reported_on,
                    effective_on=version.effective_on, incentive=request.incentive_cost_usd,
                )
                if term:
                    reservations.append(ReservationQuote(
                        term, version, version is limit.selected,
                        reservation_source.source_id if reservation_source else None, reservation_source,
                    ))
                booking = _FIXED_PRICE.search(version.source.text)
                if booking:
                    bookings.append(FixedBooking(Decimal(booking[1]), version, version is limit.selected))
                testing_quotes.extend(
                    TestingQuote(ingredient, key, version, version is limit.selected)
                    for ingredient in quotes(version.source)
                )
            state, reasons = _eligibility(context, scope, limit, relevant, tuple(restrictions))
            placements.append(PlacementConstraint(
                request.case_id, scope, ad_id, state, reasons,
                tuple(dict.fromkeys((
                    f"case_scopes:{scope_id}", f"ads:{ad_id}", request_source(context),
                    *(v.source.source_id for v in limit.versions),
                    *(v.source.source_id for group in relevant for v in group.limit.versions),
                ))),
                limit, relevant, tuple(reservations), tuple(bookings), tuple(restrictions),
                metrics.placements.get(key), validations.get(key),
            ))
        allowance = context.requirements.fields["Testing allowance"]
        return ConstraintPacket(
            context, rollout_on, context.budget_usd,
            TermSource(source.source_id.removesuffix(":question") + ":budget_usd", request.raw_values["budget_usd"]),
            context.requirements.testing_allowance_usd,
            TermSource(f"{context.requirements.source.relative_path}:{allowance.line}", allowance.value),
            evidence.scopes, tuple(placements), shared, options, portfolio_rule(source),
            tuple(testing_quotes), authored,
        )
