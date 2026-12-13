"""Classify defects and optionally revalidate one authorized replacement."""

from dataclasses import dataclass
from decimal import Decimal

from .schema import money, parse_row, placement


def action_for(verdict):
    if verdict.status == "PASS":
        return "none"
    failures = {f.code for f in verdict.findings if f.severity == "fail"}
    if failures == {"budget_reconciliation"}:
        return "reconcile"
    if failures:
        return "regenerate" if "missing_plan" not in failures else "missing_output"
    return "evidence_or_semantic_review"


@dataclass(frozen=True)
class Correction:
    original: object
    verdict: object
    row: dict | None
    trace: dict | None
    outcome: str
    replacement_trace: dict | None = None


def evaluate_with_correction(evaluator, context, row, trace=None, *, repair=False, regenerate=None):
    verdict = evaluator.evaluate(context, row, trace)
    action = action_for(verdict)
    revised = None
    if repair and trace is None and action == "reconcile":
        plan = parse_row(row)
        allocations = plan["allocations_json"]
        keys = {placement(item) for item in allocations}
        if None not in keys and len(keys) == len(allocations) and all(
            money(item.get("allocation_usd")) for item in allocations
        ):
            residual = context.budget_usd - sum((a["allocation_usd"] for a in allocations), Decimal(0))
            if money(residual):
                revised = ({**row, "unallocated_budget_usd": str(residual)}, None)
    elif regenerate is not None and action in ("regenerate", "missing_output", "reconcile"):
        revised = regenerate(context, verdict)
        if revised is not None and (revised[1] is None or revised[1] == trace):
            revised = None
    if revised is None:
        return Correction(verdict, verdict, row, trace, "unchanged")
    replacement, new_trace = revised
    checked = evaluator.evaluate(context, replacement, new_trace)
    if checked.status == "FAIL":
        return Correction(verdict, verdict, row, trace, "replacement_rejected", new_trace)
    return Correction(verdict, checked, replacement, new_trace, "corrected_and_revalidated", new_trace)
