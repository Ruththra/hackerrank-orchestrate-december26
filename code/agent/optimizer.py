"""Host-side rollout optimizer, evidence diagnostics and hypothetical reruns."""

from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from .optimization_model import Problem, cents, compile_problem, usd
from .optimization_search import SearchLimit, activity, solve
from .optimization_verify import _verify_point, objective_value, verify_optimization
from .provenance import SourceRef, request_ref
from .services import Allocation, BindingConstraint, BookingAssessment, ForecastInput, OptimizationInput
from .services import OptimizationResult
from .services import Placement, PlacementProjection


def _projection(key, legs):
    scaled = tuple(
        sum((getattr(leg, field) * qty for leg, qty in legs), Fraction())
        if all(getattr(leg, field) is not None for leg, _ in legs) else None
        for field in ("outcomes", "numerator", "denominator", "net_cents")
    )
    return PlacementProjection(
        key, *scaled[:3], scaled[3] / 100 if scaled[3] is not None else None,
        "+".join(sorted({leg.method for leg, _ in legs})),
        tuple(dict.fromkeys(source for leg, _ in legs for source in leg.sources)),
    )


def _assessments(problem):
    return tuple(BookingAssessment(
        choice.key, usd(choice.spend), tuple(_projection(leg.placement, ((leg, 1),)) for leg in choice.legs), reason,
    ) for choice, reason in problem.assessed)


def _bounds(problem, projections):
    """Only accept bounds reproduced by signed counts or the fixed-cohort audit."""
    result = []
    for projection in projections:
        if projection.method == "signed_portfolio_counts":
            for name, value in (("max_confirmed_outcomes", projection.qualifying_outcomes),
                                ("secondary_numerator", projection.secondary_numerator),
                                ("secondary_denominator", projection.secondary_denominator)):
                if value is not None and value.denominator == 1:
                    exact = Decimal(value.numerator)
                    result.append(ForecastInput(projection.placement, name, exact, exact, "count",
                                                projection.sources, "signed_portfolio_counts"))
    for item in problem.inputs.constraints.placements:
        audit = item.validation.signed_audit if item.validation else None
        if audit:
            context = problem.inputs.constraints.context
            sources = (request_ref(context, "question"), *(
                SourceRef("secondary_reports", (record,), "Signed audit cohort")
                for record in audit.audit.source_ids[1:]
            ))
            key = Placement(item.scope.scope_id, item.ad_id)
            result.append(ForecastInput(key, context.request.secondary_metric, audit.lower.value, audit.upper.value,
                                        "percent", sources, "signed_fixed_denominator_audit"))
    return tuple(sorted(result, key=lambda bound: (bound.placement, bound.metric_name)))


class BudgetOptimizer:
    """Allocate from an immutable constraint packet using integer cent decisions."""

    def __init__(self, *, node_limit: int = 20000) -> None:
        if type(node_limit) is not int or node_limit < 1:
            raise ValueError("Expected a positive integer search limit")
        self.node_limit = node_limit

    def optimize(self, inputs: OptimizationInput) -> OptimizationResult:
        try:
            problem = compile_problem(inputs)
        except (ValueError, ArithmeticError) as error:
            return OptimizationResult("unavailable", (), inputs.constraints.context.budget_usd,
                                      diagnostics=(f"invalid_optimization_problem: {error}",))
        result = self._run(problem)
        if result.status == "verified" and (errors := verify_optimization(inputs, result)):
            return OptimizationResult("unavailable", (), usd(problem.budget), exclusions=problem.exclusions,
                                      diagnostics=errors)
        return result

    def _run(self, problem: Problem) -> OptimizationResult:
        try:
            point, proof = solve(problem, self.node_limit)
        except SearchLimit:
            return OptimizationResult("unavailable", (), usd(problem.budget), exclusions=problem.exclusions,
                                      diagnostics=problem.notes + ("search_limit_before_proof",))
        if point is None:
            return OptimizationResult("infeasible", (), usd(problem.budget), exclusions=problem.exclusions,
                                      diagnostics=problem.notes + ("mandatory_rollout_constraints_unsatisfiable",),
                                      proof=proof, booking_assessments=_assessments(problem))

        errors, facts, independent = _verify_point(problem, point)
        if errors:
            return OptimizationResult("unavailable", (), usd(problem.budget), exclusions=problem.exclusions,
                                      diagnostics=problem.notes + errors)
        spend, outcomes, net = facts
        notes = problem.notes + ((independent,) if independent else ("independent_feasibility_only",))
        if not spend:
            notes += ("verified_zero_commitment",)
        total = sum(spend.values())
        value, unit = objective_value(problem, total, outcomes, net)
        pairs = tuple((choice.key, qty) for choice, qty in zip(problem.choices, point, strict=True) if qty)
        plans = defaultdict(list)
        for choice, qty in zip(problem.choices, point, strict=True):
            if qty:
                for leg in choice.legs:
                    plans[leg.placement].append((leg, qty))
        # Insertion order is the reservation sequence: exact marginal rank for
        # divisible spend, followed by stable scope/ad keys for ties.
        ordered = sorted(spend, key=lambda key: (
            -sum((leg.net_cents if leg.net_cents is not None else leg.outcomes) * qty for leg, qty in plans[key])
            / spend[key], key))
        projections = tuple(_projection(key, plans[key]) for key in ordered)
        bounds = _bounds(problem, projections)
        supported = {(b.placement, b.metric_name, b.lower, b.upper, b.unit, b.method,
                      frozenset(source.source_id for source in b.sources)) for b in bounds}
        for supplied in problem.inputs.forecasts:
            if (supplied.placement, supplied.metric_name, supplied.lower, supplied.upper, supplied.unit,
                    supplied.method, frozenset(source.source_id for source in supplied.sources)) not in supported:
                notes += (f"forecast_bound_unverified:{supplied.placement.scope_id}/"
                          f"{supplied.placement.ad_id}:{supplied.metric_name}",)
        slacks = tuple(BindingConstraint(row.label, row.places, row.sources, row.ceiling - activity(row, point),
                                         row.unit) for row in problem.resources)
        binding = tuple(row for row, resource in zip(slacks, problem.resources, strict=True)
                        if row.slack == 0 and (resource.label == "request_budget"
                                              or (resource.terms and any(point[i] for i, _ in resource.terms))))
        return OptimizationResult(
            "verified", tuple(Allocation(key, usd(spend[key])) for key in ordered),
            usd(problem.budget - total), binding, problem.exclusions, notes, pairs, projections,
            value, unit, bounds, proof, slacks, _assessments(problem),
        )

    def counterfactual(self, inputs: OptimizationInput, scenario: "RolloutScenario") -> "CounterfactualResult":
        """Re-solve a labelled hypothesis with original authorization gates fixed."""
        base = self.optimize(inputs)
        try:
            problem = compile_problem(inputs)
            adjusted = _scenario(problem, scenario)
        except (ValueError, ArithmeticError) as error:
            proposed = OptimizationResult("unavailable", (), inputs.constraints.context.budget_usd,
                                          diagnostics=(f"invalid_hypothesis: {error}",))
        else:
            proposed = self._run(adjusted)
        both_verified = base.status == proposed.status == "verified"
        changed = set(base.allocations) != set(proposed.allocations) if both_verified else None
        order_changed = tuple(a.placement for a in base.allocations) != tuple(
            a.placement for a in proposed.allocations) if both_verified else None
        return CounterfactualResult(base, proposed, changed, order_changed)


@dataclass(frozen=True)
class RolloutScenario:
    budget_usd: Decimal | None = None
    spend_caps_usd: tuple[tuple[str, Decimal], ...] = ()
    capacities: tuple[tuple[str, int], ...] = ()
    unit_value_deltas_usd: tuple[tuple[Placement, Decimal], ...] = ()


@dataclass(frozen=True)
class CounterfactualResult:
    base: OptimizationResult
    hypothetical: OptimizationResult
    allocation_changes: bool | None
    booking_sequence_changes: bool | None


def _scenario(problem, scenario):
    budget = problem.budget if scenario.budget_usd is None else cents(scenario.budget_usd)
    caps = {label: cents(amount) for label, amount in scenario.spend_caps_usd}
    capacities = dict(scenario.capacities)
    values = {key: 100 * Fraction(change) for key, change in scenario.unit_value_deltas_usd}
    if (len(caps) != len(scenario.spend_caps_usd) or len(capacities) != len(scenario.capacities)
            or len(values) != len(scenario.unit_value_deltas_usd)
            or any(type(amount) is not int or amount < 0 for amount in capacities.values())):
        raise ValueError("Invalid or duplicate scenario adjustment")
    spend_labels = {row.label for row in problem.resources if row.label.startswith(("scope_cap:", "ad_cap:", "shared_cap:"))}
    capacity_labels = {row.label for row in problem.resources if row.label.startswith("fulfillment_capacity:")}
    if not caps.keys() <= spend_labels or not capacities.keys() <= capacity_labels:
        raise ValueError("Scenario references a cap outside the authorized candidate set")
    net_placements = {leg.placement for choice in problem.choices for leg in choice.legs if leg.net_cents is not None}
    if not values.keys() <= net_placements:
        raise ValueError("Scenario references a placement without verified unit economics")
    resources = tuple(replace(row, ceiling=Fraction(
        budget if row.label == "request_budget" else caps.get(row.label, capacities.get(row.label, row.ceiling))
    )) for row in problem.resources)
    choices = []
    restored = set()
    for choice in problem.choices:
        if choice.upper == 0 and any(
            leg.placement in values and leg.net_cents is not None and
            leg.net_cents + values[leg.placement] * leg.outcomes > 0 for leg in choice.legs
        ):
            restored.update(leg.placement for leg in choice.legs)
    for choice in problem.choices:
        legs = tuple(replace(leg, net_cents=leg.net_cents + values[leg.placement] * leg.outcomes)
                     if leg.placement in values else leg for leg in choice.legs)
        # All divisible ceilings, including capacity, are already in resources.
        # Fixed alternatives retain their binary availability.
        upper = budget if choice.key.startswith("divisible:") else choice.upper
        if any(leg.placement in restored for leg in legs) and not choice.key.startswith("divisible:"):
            upper = 1
        if any(leg.outcomes <= 0 or (leg.net_cents is not None and leg.net_cents <= 0) for leg in legs):
            upper = 0
        choices.append(replace(choice, legs=legs, upper=upper))
    by_key = {choice.key: choice for choice in choices}
    assessed = tuple((by_key.get(choice.key, choice),
                      None if reason == "no_positive_objective_value" and by_key[choice.key].upper else reason)
                     for choice, reason in problem.assessed)
    exclusions = tuple(x for x in problem.exclusions
                       if x.reason != "no_positive_objective_value" or x.placement not in restored)
    return replace(problem, budget=budget, resources=resources, choices=tuple(choices), exclusions=exclusions,
                   notes=problem.notes + ("hypothetical_only_original_authorization_retained",), assessed=assessed)
