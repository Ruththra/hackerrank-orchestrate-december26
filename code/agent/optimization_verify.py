"""Feasibility and independent checks on the normalized mathematical problem."""

from collections import defaultdict
from fractions import Fraction
from itertools import product
from math import prod

from .optimization_model import Problem, cents
from .services import OptimizationInput, OptimizationResult


def _rebuild(problem, point):
    spend = defaultdict(int)
    outcomes = Fraction()
    net = Fraction()
    for choice, quantity in zip(problem.choices, point, strict=True):
        if type(quantity) is not int or quantity < 0 or quantity > choice.upper or 0 < quantity < choice.minimum:
            return None
        for leg in choice.legs:
            if quantity:
                spend[leg.placement] += leg.spend * quantity
            outcomes += leg.outcomes * quantity
            if leg.net_cents is not None:
                net += leg.net_cents * quantity
    if sum(spend.values()) > problem.budget:
        return None
    policy = problem.inputs.policy
    if policy and policy.maximum_placements is not None and len(spend) > policy.maximum_placements:
        return None
    for resource in problem.resources:
        remaining = resource.ceiling
        for index, per_unit in resource.terms:
            remaining -= per_unit * point[index]
        if remaining < 0:
            return None
    return dict(spend), outcomes, net


def _rank(problem, point, facts, *, ratio=None):
    spend, outcomes, net = facts
    cost = sum(spend.values())
    objective = problem.inputs.constraints.context.request.objective
    by_choice = []
    for choice in problem.choices:
        if problem.goal == "minimum_cost":
            per_unit = (ratio * choice.outcomes - choice.spend, -choice.spend)
        elif problem.goal == "total_net":
            per_unit = (choice.net, -choice.spend)
        elif problem.goal == "total_outcomes":
            per_unit = (choice.outcomes, -choice.spend)
        else:
            per_unit = (choice.spend, choice.net if objective == "net_value" else choice.outcomes)
        by_choice.append(per_unit)
    indices = sorted(range(len(point)), key=lambda i: (by_choice[i], -i), reverse=True)
    if problem.goal == "minimum_cost":
        scores = (Fraction(cost, outcomes) * -1, -cost)
    elif problem.goal == "total_net":
        scores = (net, -cost)
    elif problem.goal == "total_outcomes":
        scores = (outcomes, -cost)
    else:
        scores = (cost, net if objective == "net_value" else outcomes)
    return scores + tuple(point[i] for i in indices)


def objective_value(problem, spend, outcomes, net):
    if problem.goal == "minimum_cost" or (
        problem.goal == "next_dollar" and problem.inputs.constraints.context.request.objective == "cost_per_outcome"
    ):
        return (Fraction(spend, 100) / outcomes if outcomes else None), "USD per qualifying outcome"
    if (problem.goal == "total_net" or problem.inputs.constraints.context.request.objective == "net_value"):
        return net / 100, "USD net contribution"
    return outcomes, "qualifying outcomes"


def _check_laminar(problem, point, facts, ratio):
    """Check single-cent additions, removals and swaps for the laminar case."""
    groups = []
    policy = problem.inputs.policy
    if (any(choice.minimum != 1 or choice.spend != 1 for choice in problem.choices)
            or (policy and policy.maximum_placements is not None)):
        return None
    for row in problem.resources:
        coefficients = {a for _, a in row.terms}
        if not coefficients or len(row.terms) == 1:
            continue
        if len(coefficients) != 1 or min(coefficients) <= 0:
            return None
        group = {i for i, _ in row.terms}
        if any(group & previous and not (group <= previous or previous <= group) for previous in groups):
            return None
        groups.append(group)
    # A minimum-cost plan can have a mandatory positive spend or service floor.
    # The exchange certificate is restricted to nonnegative upper limits.
    if any(row.ceiling < 0 or any(a < 0 for _, a in row.terms) for row in problem.resources):
        return None
    current = _rank(problem, point, facts, ratio=ratio)
    added_to = [i for i, choice in enumerate(problem.choices) if point[i] < choice.upper]
    removed_from = [i for i, amount in enumerate(point) if amount]
    trials = [[(i, 1)] for i in added_to] + [[(i, -1)] for i in removed_from]
    trials += [[(i, 1), (j, -1)] for i in added_to for j in removed_from if i != j]
    for changes in trials:
        candidate = list(point)
        for i, change in changes:
            candidate[i] += change
        other = _rebuild(problem, candidate)
        if other is not None and _rank(problem, candidate, other, ratio=ratio) > current:
            return False
    return True


def _verify_point(problem, point, *, max_oracle_states=4096):
    facts = _rebuild(problem, point)
    if facts is None:
        return ("infeasible_selection",), None, None
    spend, outcomes, _ = facts
    ratio = Fraction(sum(spend.values()), outcomes) if problem.goal == "minimum_cost" and outcomes else None
    score = _rank(problem, point, facts, ratio=ratio)
    if prod(choice.upper + 1 for choice in problem.choices) <= max_oracle_states:
        for alternative in product(*(range(choice.upper + 1) for choice in problem.choices)):
            other = _rebuild(problem, alternative)
            if other is not None and _rank(problem, alternative, other, ratio=ratio) > score:
                return ("suboptimal_selection",), facts, None
        return (), facts, "independent_exhaustive_oracle"
    exchange = _check_laminar(problem, point, facts, ratio)
    if exchange is False:
        return ("suboptimal_selection",), facts, None
    return (), facts, "independent_laminar_exchange" if exchange else None


def verify_optimization(inputs: OptimizationInput, result: OptimizationResult) -> tuple[str, ...]:
    """Recompile from the input and verify funded rows, feasibility and available optimality checks."""
    from .optimization_model import compile_problem

    try:
        problem = compile_problem(inputs)
        balance = cents(result.unallocated_usd)
    except (ValueError, ArithmeticError):
        return ("invalid_budget_or_input",)
    if result.status != "verified":
        if result.allocations or result.selections or balance != problem.budget:
            return ("failed_result_has_commitment",)
        if result.status == "infeasible":
            domains = tuple(range(choice.upper + 1) for choice in problem.choices)
            if _rebuild(problem, (0,) * len(domains)) is not None or (
                prod(map(len, domains)) <= 4096 and
                any(_rebuild(problem, candidate) is not None for candidate in product(*domains))
            ):
                return ("false_infeasibility",)
        return ()

    selections = dict(result.selections)
    choice_ids = {choice.key for choice in problem.choices}
    if (len(selections) != len(result.selections) or not selections.keys() <= choice_ids
            or any(type(qty) is not int or qty < 1 for qty in selections.values())):
        return ("invalid_selection_ids",)
    point = tuple(selections.get(choice.key, 0) for choice in problem.choices)
    faults, facts, _ = _verify_point(problem, point)
    if faults:
        return faults
    expected, outcomes, net = facts
    try:
        actual = {row.placement: cents(row.amount_usd) for row in result.allocations}
    except (ValueError, ArithmeticError):
        return ("invalid_allocation_amount",)
    errors = []
    if len(actual) != len(result.allocations) or actual != expected:
        errors.append("allocations_disagree_with_selections")
    if sum(actual.values()) + balance != problem.budget:
        errors.append("budget_does_not_reconcile")
    if ((result.objective_value, result.objective_unit)
            != objective_value(problem, sum(expected.values()), outcomes, net)):
        errors.append("objective_disagrees_with_selections")
    slack_values = tuple(
        (row.label, row.places, row.sources, row.ceiling - sum(a * point[i] for i, a in row.terms), row.unit)
        for row in problem.resources
    )
    if tuple((r.label, r.placements, r.sources, r.slack, r.unit) for r in result.constraint_slacks) != slack_values:
        errors.append("constraint_slack_disagrees_with_selections")
    projected = defaultdict(list)
    for choice, amount in zip(problem.choices, point, strict=True):
        for leg in choice.legs if amount else ():
            projected[leg.placement].append((leg, amount))
    observed = {row.placement: row for row in result.projections}
    if set(projected) != set(observed) or len(observed) != len(result.projections):
        errors.append("projection_keys_disagree_with_selections")
    else:
        for key, legs in projected.items():
            row = observed[key]
            values = tuple(
                sum((getattr(leg, field) * amount for leg, amount in legs), Fraction())
                if all(getattr(leg, field) is not None for leg, _ in legs) else None
                for field in ("outcomes", "numerator", "denominator", "net_cents")
            )
            net_usd = values[3] / 100 if values[3] is not None else None
            if ((row.qualifying_outcomes, row.secondary_numerator, row.secondary_denominator, row.net_value_usd)
                    != (*values[:3], net_usd) or
                    set(row.sources) != {source for leg, _ in legs for source in leg.sources} or
                    row.method != "+".join(sorted({leg.method for leg, _ in legs}))):
                errors.append("projection_disagrees_with_selections")
                break
    return tuple(errors)
