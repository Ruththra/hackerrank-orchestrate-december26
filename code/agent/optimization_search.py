"""Exact integer optimization with a laminar relaxation and bounded branching."""

from fractions import Fraction
from itertools import product

from .optimization_model import Problem


class SearchLimit(RuntimeError):
    """The configured search bound was reached before an optimum was proved."""


def weights(problem: Problem, *, ratio: Fraction | None = None):
    """Return lexicographic, additive objective coefficients per decision unit."""
    net = problem.inputs.constraints.context.request.objective == "net_value"
    result = []
    for choice in problem.choices:
        if ratio is not None:
            score = (ratio * choice.outcomes - choice.spend, -choice.spend)
        elif problem.goal == "total_net":
            score = (choice.net, -choice.spend)
        elif problem.goal == "total_outcomes":
            score = (choice.outcomes, -choice.spend)
        else:
            score = (choice.spend, choice.net if net else choice.outcomes)
        result.append(score)
    return tuple(result)


def order_for(coefficients):
    return tuple(sorted(range(len(coefficients)), key=lambda i: (coefficients[i], -i), reverse=True))


def plan_score(point, coefficients, order):
    totals = tuple(sum((row[j] * amount for row, amount in zip(coefficients, point, strict=True)), Fraction())
                   for j in range(2))
    return totals + tuple(point[i] for i in order)


def activity(resource, point):
    return sum((point[i] * coefficient for i, coefficient in resource.terms), Fraction())


def _active_places(problem, indices):
    return {leg.placement for i in indices for leg in problem.choices[i].legs}


def violation(problem, point):
    return next((resource for resource in problem.resources if activity(resource, point) > resource.ceiling), None)


def _laminar_resources(problem):
    """Select nested/disjoint positive uniform rows for the exact relaxation."""
    groups = []
    for row in problem.resources:
        magnitudes = {amount for _, amount in row.terms}
        if len(magnitudes) != 1:
            continue
        magnitude = next(iter(magnitudes))
        if magnitude <= 0 or row.ceiling < 0:
            continue
        group = frozenset(i for i, _ in row.terms)
        if all(not group & other or group <= other or other <= group for other, _ in groups):
            groups.append((group, row.ceiling // magnitude))
    return tuple(groups)


def _relax(lower, upper, groups, coefficients, order):
    residuals = [cap - sum(lower[i] for i in members) for members, cap in groups]
    if any(spare < 0 for spare in residuals):
        return None
    point = list(lower)
    for i in order:
        if coefficients[i] < (0, 0):
            break
        affected = [j for j, (members, _) in enumerate(groups) if i in members]
        increment = min((upper[i] - lower[i], *(residuals[j] for j in affected)))
        point[i] += increment
        for j in affected:
            residuals[j] -= increment
    return tuple(point)


def _linear(problem, coefficients, node_limit):
    count = len(problem.choices)
    upper = tuple(choice.upper for choice in problem.choices)
    order = order_for(coefficients)
    policy = problem.inputs.policy
    active_limit = policy.maximum_placements if policy else None
    if all(room == 1 for room in upper) and count <= 12:
        best, best_score = None, None
        for node, point in enumerate(product((0, 1), repeat=count), start=1):
            if node > node_limit:
                raise SearchLimit
            if violation(problem, point) or (active_limit is not None and
                    len(_active_places(problem, (i for i, x in enumerate(point) if x))) > active_limit):
                continue
            score = plan_score(point, coefficients, order)
            if best_score is None or score > best_score:
                best, best_score = point, score
        return best, "bounded_binary_enumeration"

    groups = _laminar_resources(problem)
    stack = [((0,) * count, upper)]
    best, best_score = None, None
    nodes = 0
    while stack:
        nodes += 1
        if nodes > node_limit:
            raise SearchLimit
        lower, upper = stack.pop()
        if any(lo > hi for lo, hi in zip(lower, upper, strict=True)):
            continue
        if active_limit is not None and len(_active_places(problem, (i for i, x in enumerate(lower) if x))) > active_limit:
            continue
        if any(sum((coefficient * (lower[i] if coefficient >= 0 else upper[i])
                    for i, coefficient in row.terms), Fraction()) > row.ceiling for row in problem.resources):
            continue
        point = _relax(lower, upper, groups, coefficients, order)
        if point is None:
            continue
        score = plan_score(point, coefficients, order)
        if best_score is not None and score <= best_score:
            continue
        row = violation(problem, point)
        too_many = active_limit is not None and len(_active_places(problem, (i for i, x in enumerate(point) if x))) > active_limit
        minimum = next((i for i, x in enumerate(point) if 0 < x < problem.choices[i].minimum), None)
        if row is None and not too_many and minimum is None:
            best, best_score = point, score
            continue
        if minimum is not None:
            i = minimum
            if lower[i] == 0:
                stack.append((lower, upper[:i] + (0,) + upper[i + 1:]))
            first = problem.choices[i].minimum
            if first <= upper[i]:
                stack.append((lower[:i] + (first,) + lower[i + 1:], upper))
            continue
        directions = (
            (i for i, a in row.terms if (a > 0 and point[i] > lower[i]) or (a < 0 and point[i] < upper[i]))
            if row else (i for i, x in enumerate(point) if x and lower[i] == 0)
        )
        i = max(directions, key=lambda j: upper[j] - lower[j], default=None)
        if i is None:
            continue
        pivot = (lower[i] + upper[i]) // 2 if row else 0
        stack.append((lower, upper[:i] + (pivot,) + upper[i + 1:]))
        stack.append((lower[:i] + (pivot + 1,) + lower[i + 1:], upper))

    proof = "laminar_relaxation" if nodes == 1 else "bounded_integer_search"
    return best, proof


def solve(problem: Problem, node_limit: int):
    if problem.goal != "minimum_cost":
        return _linear(problem, weights(problem), node_limit)
    # Start at the highest per-option cost, an upper bound on any positive mix.
    # Each improvement strictly decreases the exact ratio over a finite domain.
    ratio = max((Fraction(choice.spend) / choice.outcomes for choice in problem.choices), default=Fraction())
    for _ in range(64):
        point, proof = _linear(problem, weights(problem, ratio=ratio), node_limit)
        if point is None:
            return None, proof
        spend = sum(choice.spend * x for choice, x in zip(problem.choices, point, strict=True))
        count = sum(choice.outcomes * x for choice, x in zip(problem.choices, point, strict=True))
        if count <= 0 or spend <= 0:
            raise ValueError("Minimum cost requires a positive funded cohort")
        revised = Fraction(spend) / count
        if revised == ratio:
            return point, f"fractional_{proof}"
        ratio = revised
    raise SearchLimit
