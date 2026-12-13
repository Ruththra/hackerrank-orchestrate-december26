"""Offline Stage 5 capability and financial checks over all released requests."""

import argparse
from collections import Counter
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path

from agent.evidence import Dataset, open_evidence
from agent.creative import LocalCreativeService
from agent.experiments import LocalExperimentService
from agent.optimizer import BudgetOptimizer
from agent.provenance import exact_json, result_digest
from agent.requests import InputMode, load_cases
from agent.rollout import execute_rollout, rollout_date
from agent.stage5 import Stage5Services, apply_rollout, routes
from agent.synthesis import Ledger, Preview, Requirement
from agent.model_tools import project
from agent.tools import EvidenceTools, ToolName
from stage4_acceptance import _raw_errors, _sample_expectations, _sample_matches, _source_sqlite


def _worked_services(case, context, rollout, services, expected):
    """Use worked records only for the checks after collecting actual evidence."""
    recorded = case.call(ToolName.COMPARISONS, {})
    ledger = Ledger()
    if recorded.error is None:
        ledger.add("r1", Preview(recorded, project(recorded, context)))
    question = context.request.question
    topics = [Requirement("observed_comparison", question)] if ledger.comparisons else []
    _, proposed, _, _, plans, findings = services.complete(case, rollout, ledger, topics)
    comparisons = json.loads(expected["comparisons_json"], parse_float=Decimal)
    checks = Counter()
    checks["worked_proposed_expected"] = sum(row["status"] == "proposed" for row in comparisons)
    checks["worked_proposed_produced"] = bool(proposed) if checks["worked_proposed_expected"] else 0
    for row in comparisons:
        if row["status"] == "analyzed":
            checks["worked_completed_expected"] += 1
            comp = ledger.comparisons.get(row["comparison_id"])
            if comp and comp.comparison_id in findings and {arm.arm_id for arm in comp.arms} == set(row["arms"]):
                checks["worked_completed_matched"] += 1
        elif "estimated_cost_usd" in row:
            checks["worked_priced_expected"] += 1
            if plans and all(getattr(plans[0], field) == row[field]
                             for field in ("estimated_cost_usd", "available_for_test_usd", "fits_budget")):
                checks["worked_priced_matched"] += 1
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--trace-jsonl", type=Path, required=True)
    arguments = parser.parse_args()
    dataset = Dataset(arguments.dataset_root)
    if arguments.trace_jsonl.resolve().is_relative_to(dataset.root):
        parser.error("Trace must be outside dataset")
    expected = _sample_expectations(dataset)
    optimizer, experiments = BudgetOptimizer(), LocalExperimentService()
    services = Stage5Services(LocalCreativeService(dataset=dataset), experiments)
    totals = {}
    with open_evidence(dataset) as reader, closing(_source_sqlite(dataset)) as raw, arguments.trace_jsonl.open(
        "x", encoding="utf-8"
    ) as trace:
        for mode in InputMode:
            counts = Counter()
            registry = load_cases(dataset, mode=mode)
            evidence = EvidenceTools(dataset, reader, registry)
            for context in registry:
                request = context.request
                case = evidence.bind(context, authorized_rollout_on=rollout_date(context))
                before = execute_rollout(case, optimizer)
                after = apply_rollout(case, optimizer)
                repeated = apply_rollout(case, optimizer)
                capability = routes(request.question, after.inputs.constraints)
                counts.update(name for name, selected in capability.items() if selected)
                plan = experiments.propose(inputs) if (inputs := after.experiment_input()) and capability["experiment"] else None
                errors = _raw_errors(raw, context, after)
                mismatch = result_digest(after.result) != result_digest(repeated.result)
                if plan and plan.available_for_test_usd != after.result.unallocated_usd:
                    errors.append("quote_residual_mismatch")
                reasons = {reason for excluded in before.exclusions() for reason in excluded.reason.split(",")}
                prior_hold = None
                if not before.result.allocations and mode is InputMode.SCORED:
                    if "served_creative_clearance_required" in reasons:
                        prior_hold = "served"
                    elif "placement_approval" in reasons:
                        prior_hold = "placement"
                    else:
                        prior_hold = "other"
                    counts[prior_hold + "_hold"] += 1
                    counts[prior_hold + "_released"] += int(bool(after.result.allocations))
                sample_match = None
                if mode is InputMode.SAMPLE:
                    sample_match = _sample_matches(after.result, expected[request.case_id], request.question)
                    counts["worked_allocation_match"] += int(sample_match)
                    counts.update(_worked_services(case, context, after, services, expected[request.case_id]))
                counts.update({
                    "cases": 1, "verified": int(after.verified), "funded": int(bool(after.result.allocations)),
                    "constraint_errors": len(errors) + len(after.violations), "repeat_mismatch": int(mismatch),
                    "priced_plans": int(plan is not None and bool(plan.quote_options)),
                })
                print(exact_json({
                    "case_id": request.case_id, "mode": mode, "routes": capability, "prior_hold": prior_hold,
                    "worked_allocation_match": sample_match, "raw_errors": errors, "repeat_mismatch": mismatch,
                    "stage4_allocations": before.result.allocations, "stage5": after.trace(), "experiment": plan,
                }), file=trace)
            totals[mode] = dict(counts)
    print(exact_json(totals))
    return int(any(totals[mode]["constraint_errors"] or totals[mode]["repeat_mismatch"] for mode in InputMode)
               or totals[InputMode.SAMPLE]["worked_allocation_match"] != 37)


if __name__ == "__main__":
    raise SystemExit(main())
