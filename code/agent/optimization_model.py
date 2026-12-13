"""Compile case-bound evidence into an exact, finite rollout problem."""

from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
import re

from .constraint_terms import TermSource
from .constraints import Eligibility, LimitResolution
from .decision import MetricState
from .guardrails import MetricStatus, Verdict, evaluate_signed_audit, minimum_outcomes
from .provenance import SourceRef, brief_ref, request_ref
from .requests import Objective, SecondaryOperator
from .services import CandidateExclusion, OptimizationInput, Placement, RolloutPolicy
from .temporal import Availability


_BLOCK = re.compile(r"\bWe can run one more \$(\d+(?:\.\d+)?) block\b", re.I)
_REQUEST_BUDGET_SLOT = re.compile(
    r"(?:^Which creative earns the next \$(\d+(?:\.\d+)?)\b|"
    r"(?:^|[.!?]\s+)Where should the next \$(\d+(?:\.\d+)?) go\?)", re.I,
)
_OPERATIONS_SPEND = re.compile(
    r"(?P<market>[^.]+) operations cleared up to \$(?P<amount>\d+(?:\.\d+)?) "
    r"of additional spend for this placement and variant\.",
    re.I,
)


def cents(amount: Decimal) -> int:
    if type(amount) is not Decimal or not amount.is_finite() or amount < 0:
        raise ValueError("Expected nonnegative finite USD")
    exact = Fraction(amount) * 100
    if exact.denominator != 1:
        raise ValueError("Expected USD expressible in whole cents")
    return int(exact)


def usd(amount: int) -> Decimal:
    dollars, remainder = divmod(amount, 100)
    return Decimal(f"{dollars}.{remainder:02d}")


def term_ref(context, source: TermSource) -> SourceRef:
    if source.source_id.startswith("ad-limit_"):
        return SourceRef("ad_limits", (source.source_id,), source.text, source.reported_on)
    if source.source_id.startswith("ad_"):
        return SourceRef("ads", (source.source_id,), source.text)
    if source.source_id.startswith("media/"):
        return SourceRef("media", (source.source_id,), source.text)
    if source.source_id.startswith("video-segment_"):
        return SourceRef("video_segment_metrics", (source.source_id,), source.text, source.reported_on)
    field = "budget_usd" if source.source_id.endswith(":budget_usd") else "question"
    ref = request_ref(context, field)
    return SourceRef(ref.source, ref.key, source.text, source.reported_on, field=field)


@dataclass(frozen=True)
class Leg:
    placement: Placement
    spend: int
    outcomes: Fraction
    numerator: Fraction | None
    denominator: Fraction | None
    net_cents: Fraction | None
    method: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class Choice:
    key: str
    legs: tuple[Leg, ...]
    upper: int
    minimum: int = 1

    @property
    def spend(self) -> int:
        return sum(leg.spend for leg in self.legs)

    @property
    def outcomes(self) -> Fraction:
        return sum((leg.outcomes for leg in self.legs), Fraction())

    @property
    def net(self) -> Fraction:
        return sum((leg.net_cents for leg in self.legs if leg.net_cents is not None), Fraction())


@dataclass(frozen=True)
class Resource:
    label: str
    terms: tuple[tuple[int, Fraction], ...]
    ceiling: Fraction
    places: tuple[Placement, ...]
    sources: tuple[SourceRef, ...]
    unit: str


@dataclass(frozen=True)
class Problem:
    inputs: OptimizationInput
    budget: int
    goal: str
    choices: tuple[Choice, ...]
    resources: tuple[Resource, ...]
    exclusions: tuple[CandidateExclusion, ...]
    notes: tuple[str, ...]
    assessed: tuple[tuple[Choice, str | None], ...] = ()


def _placement_refs(context, item) -> tuple[SourceRef, ...]:
    refs = [
        SourceRef("case_scopes", (item.scope.scope_id,), "Case-owned scope and scope spend limit"),
        SourceRef("ads", (item.ad_id,), "Owned advertisement"),
        request_ref(context, "secondary_limit_pct"),
        request_ref(context, "success_event"),
    ]
    if selected := item.ad_limit.selected:
        refs.append(term_ref(context, selected.source))
    else:
        refs.extend(term_ref(context, version.source) for version in item.ad_limit.versions)
    for restriction in item.restrictions:
        refs.append(term_ref(context, restriction.source))
    if item.validation:
        for metric, table in ((item.validation.primary, "outcome_reports"),
                              (item.validation.secondary.metric, "secondary_reports")):
            refs.extend(SourceRef(table, (row.report_id,), "Selected report", row.published_on)
                        for row in metric.timings)
        if item.validation.signed_audit:
            refs.append(request_ref(context, "question"))
    if item.historical:
        coverage = item.historical.metrics["max_confirmed_outcomes"].coverage
        refs.extend(SourceRef("delivery_report", (key,), "Scoped qualifying delivery")
                    for key in coverage.all_delivery_ids)
        if terms := item.historical.financial.terms:
            field = "outcome_value_usd" if terms.source_id.endswith(":outcome_value_usd") else "question"
            refs.append(request_ref(context, field))
            if terms.incentive is not None:
                refs.append(request_ref(context, "incentive_cost_usd"))
    return tuple(dict.fromkeys(refs))


def _date_applies(limit, packet) -> bool:
    day = packet.rollout_on
    return bool(day and limit.reported_on <= packet.context.request.as_of
                and limit.effective_on <= day
                and (limit.effective_through is None or day <= limit.effective_through))


def _operations_spend_approval(item) -> bool:
    selected = item.ad_limit.selected
    if not selected or not selected.capacity or selected.capacity.remaining <= 0 or selected.capacity.unit is not None:
        return False
    approval = _OPERATIONS_SPEND.fullmatch(selected.source.text.strip())
    return bool(approval and approval["market"].casefold() == (item.scope.region or "").casefold()
                and Decimal(approval["amount"]) == selected.max_spend_usd)


def _gate(item, packet, excluded, *, signed_projection: bool, request_budget_slot: bool) -> str | None:
    key = Placement(item.scope.scope_id, item.ad_id)
    if key in excluded:
        return "host_withheld"
    spend_approval = item.reasons == ("capacity_unit_unknown",) and _operations_spend_approval(item)
    request_approval = (request_budget_slot and item.reasons == ("spend_ceiling_missing",)
                        and item.ad_limit.resolution is LimitResolution.ABSENT)
    if item.scope.eligible is not True or (
        item.eligibility is not Eligibility.ELIGIBLE and not (spend_approval or request_approval)
    ):
        return ",".join(item.reasons) or "placement_ineligible"
    if item.ad_limit.resolution not in (LimitResolution.ABSENT, LimitResolution.SELECTED):
        return "ad_limit_unresolved"
    if item.ad_limit.selected and not _date_applies(item.ad_limit.selected, packet):
        return "ad_limit_outside_authorized_dates"
    if item.ad_limit.resolution is LimitResolution.SELECTED and item.ad_limit.selected is None:
        return "ad_limit_unresolved"
    if not request_approval and (item.local_ceiling_usd is None or item.local_ceiling_usd <= 0):
        return "no_verified_local_headroom"

    validation = item.validation
    has_floor = any(r.kind == "minimum_confirmed_outcomes" for r in packet.restrictions + item.restrictions)
    if has_floor and (not validation or not validation.minimum_outcomes
                      or validation.minimum_outcomes.verdict is not Verdict.PASS):
        return "minimum_confirmed_outcomes_not_met"
    if signed_projection:
        return None
    if validation is None or item.historical is None:
        return "guardrail_unavailable"
    if validation.signed_audit:
        audit = validation.signed_audit.audit
        if (audit.scope_id, audit.ad_id) != (key.scope_id, key.ad_id):
            return "audit_scope_unverified"
        guardrail = evaluate_signed_audit(audit, packet.context).guardrail
        return None if guardrail.verdict is Verdict.PASS else "guardrail_failed"
    request = packet.context.request
    guardrail = validation.secondary
    if (guardrail.metric.status is not MetricStatus.CONFIRMED or guardrail.verdict is Verdict.UNKNOWN
            or guardrail.metric.name != request.secondary_metric or
            not guardrail.metric.timings or
            any(row.published_on > request.as_of or row.availability is not Availability.OBSERVED
                for row in guardrail.metric.timings)):
        return "guardrail_unresolved"
    metrics = item.historical.metrics
    n, d = metrics["secondary_numerator"], metrics["secondary_denominator"]
    if (n.state is not MetricState.AVAILABLE or d.state is not MetricState.AVAILABLE
            or type(n.value) is not int or type(d.value) is not int or not 0 <= n.value <= d.value or not d.value):
        return "guardrail_unresolved"
    gap = Fraction(request.secondary_limit_pct) * d.value - 100 * n.value
    if (gap < 0 if request.secondary_operator is SecondaryOperator.AT_MOST else gap > 0):
        return "guardrail_failed"
    return None


def _history(item, packet):
    """Read a full compatible owned cohort rather than a displayed or pooled proxy."""
    if item.historical is None:
        return None
    metrics = item.historical.metrics
    count = metrics["max_confirmed_outcomes"]
    coverage = count.coverage
    item_key = (item.case_id, packet.context.request.campaign_id, (item.scope.scope_id,), item.ad_id)
    if (count.state is not MetricState.AVAILABLE or type(count.value) is not int or count.value <= 0
            or (coverage.case_id, coverage.campaign_id, coverage.scope_ids, coverage.ad_id) != item_key
            or not coverage.all_delivery_ids
            or set(coverage.included_delivery_ids) != set(coverage.all_delivery_ids)
            or coverage.excluded or coverage.included_spend_usd <= 0
            or (len(coverage.all_delivery_ids) > 1 and not coverage.compatibility_source)):
        return None
    timing = item.validation.primary.timings if item.validation else ()
    if {t.report_id for t in timing} != set(coverage.selected_report_ids) or any(
        t.published_on > packet.context.request.as_of or t.availability is not Availability.OBSERVED
        for t in timing
    ):
        return None
    n, d = metrics["secondary_numerator"], metrics["secondary_denominator"]
    if (n.state is not MetricState.AVAILABLE or d.state is not MetricState.AVAILABLE
            or n.coverage.included_delivery_ids != coverage.included_delivery_ids
            or d.coverage.included_delivery_ids != coverage.included_delivery_ids
            or type(n.value) is not int or type(d.value) is not int or not 0 <= n.value <= d.value or d.value == 0
            or (item.validation and item.validation.signed_audit)):
        return count.value, cents(coverage.included_spend_usd), None, None
    return count.value, cents(coverage.included_spend_usd), n.value, d.value


def _money_margin(item, packet) -> Fraction | None:
    resolution = item.historical.financial
    terms = resolution.terms
    if not terms or resolution.reason != "resolved":
        return None
    if terms.reported_on and terms.reported_on > packet.context.request.as_of:
        return None
    if terms.effective_on and (packet.rollout_on is None or terms.effective_on > packet.rollout_on):
        return None
    return 100 * (Fraction(terms.unit_value) - Fraction(terms.incentive or 0))


def _choice(item, packet, key, refs, mode, block):
    history = _history(item, packet)
    if history is None:
        return None, "qualifying_evidence_unavailable"
    count, spend, numerator, denominator = history
    unit_yield = Fraction(count, spend)
    objective = packet.context.request.objective
    selected = item.ad_limit.selected
    capacity = selected.capacity if selected else None
    if mode == "reservation":
        quote = next((q for q in item.reservations if q.selected_for_rollout and q.limit == selected), None)
        if (quote is None or quote.terms.incentive is None or quote.terms.reservation_price is None
                or quote.maximum_purchases != 1 or quote.proratable or not quote.exclusive_group):
            return None, "signed_reservation_unavailable"
        price = cents(quote.terms.reservation_price)
        if price != cents(packet.remaining_budget_usd):
            return None, "reservation_is_not_full_budget"
        outcomes = Fraction(unit_yield * price // 1)
        margin = 100 * (Fraction(quote.terms.unit_value) - Fraction(quote.terms.incentive))
        refs += (request_ref(packet.context, "incentive_cost_usd"),)
        method = "signed_reservation_whole_outcomes"
    elif mode == "count_block":
        quote = next((q for q in item.fixed_bookings if q.selected_for_rollout and q.limit == selected), None)
        if quote is None or quote.proratable or quote.maximum_purchases != 1:
            return None, "signed_booking_unavailable"
        price = cents(quote.price_usd)
        outcomes = Fraction(unit_yield * price // 1)
        margin = None
        method = "signed_booking_whole_outcomes"
    else:
        price = block if mode == "value_block" else 1
        outcomes = unit_yield * price
        margin = _money_margin(item, packet) if objective is Objective.NET_VALUE else None
        if objective is Objective.NET_VALUE and margin is None:
            return None, "unit_economics_unresolved"
        method = "conditional_scoped_historical_yield"
    net = outcomes * margin - price if margin is not None else None
    if price <= 0:
        return None, "invalid_booking_price"
    no_value = outcomes <= 0 or (net is not None and net <= 0)

    local_ceiling = item.local_ceiling_usd
    upper = 1 if mode != "divisible" else cents(
        packet.remaining_budget_usd if local_ceiling is None else local_ceiling
    )
    if capacity and not _operations_spend_approval(item):
        if capacity.unit != "qualifying outcomes":
            return None, "capacity_to_qualifying_outcomes_unverified"
        if outcomes:
            upper = min(upper, int(Fraction(capacity.remaining) // outcomes))
        if upper <= 0:
            return None, "qualifying_capacity_exhausted"
    minimum = max((cents(r.amount_usd) for r in item.restrictions if r.kind == "minimum_spend"
                   and r not in packet.restrictions and r.amount_usd is not None), default=0)
    units = max(1, -(-minimum // price))
    if upper < units:
        return None, "placement_spend_floor_exceeds_room"
    counts = (None, None) if numerator is None else (
        Fraction(numerator * price, spend), Fraction(denominator * price, spend)
    )
    if mode in {"reservation", "count_block"}:  # Their guardrails use settled historical reports.
        counts = None, None
    name = f"{mode}:{key.scope_id}:{key.ad_id}"
    return (Choice(name, (Leg(key, price, outcomes, *counts, net, method, refs),),
                   0 if no_value else upper, units),
            "no_positive_objective_value" if no_value else None)


def _resource(label, choices, places, ceiling, sources, unit="cents", quantity=None):
    places = frozenset(places)
    terms = []
    for i, choice in enumerate(choices):
        value = sum((leg.spend if quantity is None else quantity(leg))
                    for leg in choice.legs if leg.placement in places)
        if value:
            terms.append((i, Fraction(value)))
    return Resource(label, tuple(terms), Fraction(ceiling), tuple(sorted(places)), tuple(sources), unit)


def _comparison_cohorts(inputs, items):
    """Use a recorded disjoint arm only when it covers the entire exact placement."""
    context = inputs.constraints.context
    candidates = defaultdict(list)
    for comparison in inputs.comparisons:
        if comparison.issues or not comparison.exposure_basis:
            continue
        for arm in comparison.arms:
            if (arm.issues or not arm.performance or not arm.primary or not arm.secondary
                    or len(arm.assignments) < 2):
                continue
            keys = {Placement(a.scope.scope_id, a.ad_id) for a in arm.assignments}
            if len(keys) != 1:
                continue
            key = next(iter(keys))
            item = items.get(key)
            if item is None or item.historical is None or item.validation is None:
                continue
            full = item.historical.metrics["max_confirmed_outcomes"].coverage.all_delivery_ids
            pooled = arm.performance.metrics["max_confirmed_outcomes"]
            if (pooled.coverage.compatibility_source != comparison.comparison_id
                    or {a.delivery_id for a in arm.assignments} != set(full)
                    or set(pooled.coverage.all_delivery_ids) != set(full)
                    or any(a.comparison_id != comparison.comparison_id or a.scope != item.scope
                           or a.reported_on > context.request.as_of for a in arm.assignments)):
                continue
            validation = replace(item.validation, primary=arm.primary, secondary=arm.secondary,
                                 minimum_outcomes=minimum_outcomes(pooled, context))
            refs = tuple(SourceRef("ab_tests", a.identity, "Verified disjoint comparison arm", a.reported_on)
                         for a in arm.assignments)
            candidates[key].append((replace(item, historical=arm.performance, validation=validation), refs))
    sources = {}
    for key, options in candidates.items():
        if len(options) == 1:
            items[key], sources[key] = options[0]
    return sources


def compile_problem(inputs: OptimizationInput) -> Problem:
    packet = inputs.constraints
    context, budget = packet.context, cents(packet.remaining_budget_usd)
    request = context.request
    if budget != cents(request.budget_usd) or (packet.rollout_on is not None and packet.rollout_on < request.as_of):
        raise ValueError("Budget or authorized rollout date disagrees with the request")
    scopes = {s.scope_id: s for s in packet.scopes}
    items = {Placement(x.scope.scope_id, x.ad_id): x for x in packet.placements}
    if (len(scopes) != len(packet.scopes) or len(items) != len(packet.placements)
            or any(s.case_id != request.case_id for s in scopes.values())
            or any(x.case_id != request.case_id or scopes.get(key.scope_id) != x.scope
                   for key, x in items.items())):
        raise ValueError("Constraint packet contains duplicate or foreign scopes or placements")
    shared_selections = {}
    for group in packet.shared_caps:
        members = tuple(Placement(*member) for member in group.members)
        if not members or len(set(members)) != len(members) or not set(members) <= items.keys():
            raise ValueError("Shared cap contains invalid placement membership")
        for key in members:
            shared_selections.setdefault(key, []).append(group)
    for key, item in items.items():
        if set(shared_selections.get(key, ())) != set(item.shared_caps):
            raise ValueError("Shared cap membership disagrees with the placement packet")
    comparison_refs = _comparison_cohorts(inputs, items)
    policy = inputs.policy or RolloutPolicy(
        goal={Objective.COST_PER_OUTCOME: "next_dollar", Objective.NET_VALUE: "total_net",
              Objective.MAX_CONFIRMED_OUTCOMES: "total_outcomes"}[request.objective])
    allowed_goals = {
        Objective.COST_PER_OUTCOME: ("next_dollar", "minimum_cost"),
        Objective.NET_VALUE: ("total_net", "next_dollar"),
        Objective.MAX_CONFIRMED_OUTCOMES: ("total_outcomes", "next_dollar"),
    }
    case_sources = {request_ref(context, name).source_id for name in request.raw_values}
    case_sources.update(brief_ref(context, name).source_id for name in context.requirements.fields)
    case_sources.update(ref.source_id for item in items.values() for ref in _placement_refs(context, item))
    case_sources.update(ref.source_id for refs in comparison_refs.values() for ref in refs)
    scopes_with_minimums = dict(policy.scope_minimums_usd)
    if (policy.goal not in allowed_goals[request.objective]
            or type(policy.minimum_outcomes) is not int or policy.minimum_outcomes < 0
            or (policy.maximum_placements is not None and
                (type(policy.maximum_placements) is not int or policy.maximum_placements < 1))
            or not set(policy.excluded_placements) <= items.keys()
            or len(scopes_with_minimums) != len(policy.scope_minimums_usd)
            or not scopes_with_minimums.keys() <= scopes.keys()
            or (inputs.policy is not None and not policy.sources)
            or any(ref.source_id not in case_sources or
                   (ref.published_on and ref.published_on > request.as_of) for ref in policy.sources)):
        raise ValueError("Invalid or unsourced host rollout policy")

    question = request.question.casefold()
    request_slot = _REQUEST_BUDGET_SLOT.search(request.question)
    request_budget_slot = bool(request_slot and Decimal(request_slot[1] or request_slot[2]) == packet.remaining_budget_usd
                               and len({x.scope_id for x in packet.scopes if x.eligible is True}) == 1)
    block_match = _BLOCK.search(request.question)
    block = cents(Decimal(block_match[1])) if block_match else None
    mode = "divisible"
    if packet.fixed_options or packet.portfolio or "three fixed booking options" in question:
        mode = "portfolio"
    elif ("reservations are full-budget alternatives" in question
          or any(x.reservations for x in items.values())):
        mode = "reservation"
    elif ("book at most one complete block" in question or any(x.fixed_bookings for x in items.values())):
        mode = "count_block"
    elif block_match:
        mode = "value_block"
    if (mode == "portfolio" and request.objective is not Objective.MAX_CONFIRMED_OUTCOMES
            or mode == "count_block" and request.objective is not Objective.MAX_CONFIRMED_OUTCOMES
            or mode in {"reservation", "value_block"} and request.objective is not Objective.NET_VALUE):
        raise ValueError("Booking type disagrees with the objective")
    if mode == "portfolio" and (not packet.fixed_options or not packet.portfolio):
        raise ValueError("Signed portfolio model is incomplete")

    notes = [f"booking_mode={mode}", f"policy={policy.goal}"]
    if request_budget_slot:
        notes.append("single_scope_next_spend_uses_request_budget")
    if mode in {"divisible", "value_block"}:
        notes.append("Historical efficiency is conditional on unchanged eligible delivery and response.")
    refs = {key: _placement_refs(context, item) + comparison_refs.get(key, ()) + policy.sources +
            ((request_ref(context, "question"), request_ref(context, "budget_usd")) if request_budget_slot else ())
            for key, item in items.items()}
    reasons = {}
    accepted = set()
    choices = []
    assessed = []
    for key, item in sorted(items.items()):
        reason = _gate(item, packet, policy.excluded_placements, signed_projection=mode == "portfolio",
                       request_budget_slot=request_budget_slot and mode == "divisible")
        for group in shared_selections.get(key, ()):
            selected = group.limit.selected
            if (group.limit.resolution is not LimitResolution.SELECTED or selected is None
                    or selected.max_spend_usd is None or not _date_applies(selected, packet)):
                reason = reason or "shared_cap_unresolved"
        if reason:
            reasons[key] = reason
            if reason in {"guardrail_failed", "guardrail_unresolved"} and mode in {
                "reservation", "count_block", "value_block",
            }:
                candidate, _ = _choice(item, packet, key, refs[key], mode, block)
                if candidate:
                    assessed.append((candidate, reason))
        elif mode == "portfolio":
            accepted.add(key)
        else:
            candidate, reason = _choice(item, packet, key, refs[key], mode, block)
            if candidate is not None and mode != "divisible":
                assessed.append((candidate, reason))
            if reason:
                reasons[key] = reason
            if not reason or (candidate is not None and reason == "no_positive_objective_value"):
                choices.append(candidate)

    if mode == "portfolio":
        names = {option.name for option in packet.fixed_options}
        if len(names) != len(packet.fixed_options):
            raise ValueError("Duplicate fixed option names")
        for option in sorted(packet.fixed_options, key=lambda x: x.name):
            placements = tuple(Placement(leg.scope_id, leg.ad_id) for leg in option.legs)
            if (not placements or len(set(placements)) != len(placements) or not set(placements) <= items.keys()
                    or option.proratable or option.maximum_purchases != 1
                    or not set(option.overlaps) <= names or option.name in option.overlaps
                    or (option.source.reported_on and option.source.reported_on > request.as_of)
                    or (option.source.effective_on and
                        (packet.rollout_on is None or option.source.effective_on > packet.rollout_on))):
                raise ValueError("Invalid signed portfolio option")
            legs = []
            for key, leg in zip(placements, option.legs, strict=True):
                if (any(type(value) is not int for value in (leg.qualifying_outcomes, leg.secondary_numerator,
                                                            leg.secondary_denominator))
                        or not 0 <= leg.secondary_numerator <= leg.secondary_denominator
                        or leg.secondary_denominator <= 0 or leg.qualifying_outcomes < 0 or not cents(leg.spend_usd)):
                    raise ValueError("Invalid signed portfolio projection")
                selected = items[key].ad_limit.selected
                capacity = selected.capacity if selected else None
                if capacity and (capacity.unit != "qualifying outcomes" or
                                 leg.qualifying_outcomes > capacity.remaining):
                    break
                legs.append(Leg(key, cents(leg.spend_usd), Fraction(leg.qualifying_outcomes),
                                Fraction(leg.secondary_numerator), Fraction(leg.secondary_denominator),
                                None, "signed_portfolio_counts", refs[key] + (term_ref(context, option.source),)))
            if len(legs) == len(placements) and set(placements) <= accepted:
                choice = Choice(f"option:{option.name}", tuple(legs), 1)
                choices.append(choice)
                assessed.append((choice, None))
            else:
                notes.append(f"fixed_option_unavailable={option.name}")
        included = {leg.placement for choice in choices for leg in choice.legs}
        reasons.update((key, "no_eligible_signed_option") for key in accepted - included)

    choices.sort(key=lambda x: x.key)
    choices = tuple(choices)
    used = {leg.placement for choice in choices for leg in choice.legs}
    resources = [_resource("request_budget", choices, used, budget,
                           (term_ref(context, packet.budget_source),))]
    by_scope = defaultdict(set)
    for key in sorted(used):
        item = items[key]
        by_scope[key.scope_id].add(key)
        selected = item.ad_limit.selected
        if selected and selected.max_spend_usd is not None:
            resources.append(_resource(f"ad_cap:{key.scope_id}:{key.ad_id}", choices, (key,),
                                       cents(selected.max_spend_usd), (term_ref(context, selected.source),)))
        if selected and selected.capacity and selected.capacity.unit == "qualifying outcomes":
            resources.append(_resource(f"fulfillment_capacity:{key.scope_id}:{key.ad_id}", choices, (key,),
                                       selected.capacity.remaining, (term_ref(context, selected.source),),
                                       "qualifying outcomes", lambda leg: leg.outcomes))
    for scope_id, places in sorted(by_scope.items()):
        if (cap := scopes[scope_id].max_spend_usd) is not None:
            resources.append(_resource(f"scope_cap:{scope_id}", choices, places, cents(cap),
                                       (SourceRef("case_scopes", (scope_id,), "Scope spend limit"),)))
    for group in sorted(packet.shared_caps, key=lambda group: (tuple(sorted(group.members)), group.membership_source.text)):
        places = {Placement(*key) for key in group.members} & used
        if places:
            selected = group.limit.selected
            resources.append(_resource("shared_cap:" + "|".join(f"{p.scope_id}/{p.ad_id}" for p in sorted(places)),
                                       choices, places, cents(selected.max_spend_usd),
                                       (term_ref(context, group.membership_source), term_ref(context, selected.source))))

    if mode in {"reservation", "value_block", "count_block"} and choices:
        resources.append(Resource("single_booking", tuple((i, Fraction(1)) for i in range(len(choices))),
                                  Fraction(1), tuple(sorted(used)), (request_ref(context, "question"),), "bookings"))
    if mode == "portfolio":
        pairs = {tuple(sorted((f"option:{option.name}", f"option:{peer}")))
                 for option in packet.fixed_options for peer in option.overlaps}
        positions = {choice.key: i for i, choice in enumerate(choices)}
        for a, b in sorted(pairs):
            if a in positions and b in positions:
                resources.append(Resource(f"overlap:{a}|{b}", ((positions[a], Fraction(1)),
                                          (positions[b], Fraction(1))), Fraction(1), tuple(sorted(used)),
                                          (term_ref(context, packet.portfolio.source),), "bookings"))
        portfolio = packet.portfolio
        market_places = defaultdict(set)
        for p in used:
            scope = scopes[p.scope_id]
            market_places[scope.country, scope.region].add(p)

        def add_guardrail(label, places, threshold, operator):
            if not 0 <= threshold <= 100:
                raise ValueError("Invalid portfolio rate threshold")
            sign = 1 if operator is SecondaryOperator.AT_MOST else -1
            resources.append(_resource(label, choices, places, 0, (term_ref(context, portfolio.source),),
                                       "percentage points × reviewed units",
                                       lambda leg: sign * (100 * leg.numerator - Fraction(threshold) * leg.denominator)))

        add_guardrail("portfolio_guardrail", used, portfolio.portfolio_limit_pct, request.secondary_operator)
        if portfolio.local_market_limit_pct is not None:
            for (country, market), places in sorted(market_places.items(), key=lambda entry: sorted(entry[1])):
                if not market:
                    raise ValueError("Market identity is needed for the local portfolio guardrail")
                add_guardrail(f"local_guardrail:{country}/{market}", places, portfolio.local_market_limit_pct,
                              SecondaryOperator.AT_MOST)

    spend_floor = max([cents(policy.minimum_spend_usd)] + [
        cents(r.amount_usd) for r in packet.restrictions if r.kind == "minimum_spend" and r.amount_usd is not None
    ])
    if policy.goal == "minimum_cost":
        spend_floor = max(spend_floor, 1)
    if spend_floor:
        resources.append(_resource("minimum_rollout_spend", choices, used, -spend_floor,
                                   (request_ref(context, "question"),) + policy.sources,
                                   quantity=lambda leg: -leg.spend))
    if policy.minimum_outcomes:
        resources.append(_resource("minimum_rollout_outcomes", choices, used, -policy.minimum_outcomes,
                                   policy.sources, "qualifying outcomes", lambda leg: -leg.outcomes))
    for scope_id, minimum in sorted(scopes_with_minimums.items()):
        resources.append(_resource(f"minimum_scope_spend:{scope_id}", choices, by_scope[scope_id], -cents(minimum),
                                   policy.sources, quantity=lambda leg: -leg.spend))

    exclusions = tuple(CandidateExclusion(key, reason, refs[key]) for key, reason in sorted(reasons.items()))
    return Problem(inputs, budget, policy.goal, choices, tuple(resources), exclusions, tuple(notes),
                   tuple(sorted(assessed, key=lambda pair: pair[0].key)))
