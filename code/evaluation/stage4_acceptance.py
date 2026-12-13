"""Run offline Stage 4 acceptance, separate from the scored agent evaluator."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from statistics import median
from time import perf_counter_ns

from agent.evidence import Dataset, open_evidence
from agent.optimization_model import compile_problem
from agent.optimizer import BudgetOptimizer
from agent.provenance import exact_json, result_digest
from agent.requests import InputMode, load_cases
from agent.rollout import execute_rollout, rollout_date
from agent.synthesis import CSV_HEADER
from agent.tools import EvidenceTools


def _source_sqlite(dataset):
    def uri(name):
        return (dataset.root / (name + ".sqlite")).as_uri() + "?mode=ro"

    db = sqlite3.connect(uri("ads"), uri=True)
    try:
        for database in ("case_scopes", "ad_limits", "outcome_reports", "secondary_reports", "delivery_report"):
            db.execute(f"ATTACH DATABASE ? AS {database}", (uri(database),))
    except sqlite3.Error:
        db.close()
        raise
    return db


def _raw_errors(db, context, execution):
    request = context.request
    horizon = execution.inputs.constraints.rollout_on
    result = execution.result
    errors = []
    by_scope = defaultdict(Decimal)
    case_key = {"case_id": request.case_id, "campaign_id": request.campaign_id, "cutoff": request.as_of.isoformat()}
    for allocation in result.allocations:
        key = allocation.placement
        spend = allocation.amount_usd
        args = {**case_key, "scope": key.scope_id, "ad": key.ad_id, "start": horizon.isoformat() if horizon else None}
        row = db.execute("""
            SELECT s.max_spend_usd FROM case_scopes.case_scopes s, main.ads a
            WHERE s.scope_id=:scope AND s.case_id=:case_id AND s.eligible=1
              AND a.ad_id=:ad AND a.campaign_id=:campaign_id AND a.ad_source='campaign'
        """, args).fetchone()
        if row is None or spend <= 0 or spend != spend.quantize(Decimal(".01")):
            errors.append("raw_ineligible_or_noncent_allocation")
            continue
        by_scope[key.scope_id] += spend
        scope_max = row[0]
        if scope_max is not None and by_scope[key.scope_id] > Decimal(str(scope_max)):
            errors.append("raw_scope_cap")
        limit = db.execute("""
            SELECT max_spend_usd, remaining_capacity FROM ad_limits.ad_limits
            WHERE scope_id=:scope AND ad_id=:ad AND reported_on <= :cutoff AND effective_on <= :start
            ORDER BY effective_on DESC, reported_on DESC LIMIT 1
        """, args).fetchone()
        if limit and ((limit[0] is not None and spend > Decimal(str(limit[0]))) or limit[1] == 0):
            errors.append("raw_ad_cap")
    funded = {a.placement: a.amount_usd for a in result.allocations}
    if len(funded) != len(result.allocations):
        errors.append("raw_duplicate_placement")
    reconciles = sum(funded.values(), result.unallocated_usd) == request.budget_usd
    if not reconciles or result.unallocated_usd < 0:
        errors.append("raw_budget_reconciliation")
    # Every cited historical report must resolve through an owned delivery at cutoff.
    for projection in result.projections:
        for ref in projection.sources:
            if ref.source not in ("outcome_reports", "secondary_reports"):
                continue
            args = {**case_key, "scope": projection.placement.scope_id, "ad": projection.placement.ad_id,
                    "record": ref.source_id}
            family = ref.source  # Restricted to the literal table names above.
            visible = db.execute(f"""
                SELECT 1 FROM {family}.{family} r
                JOIN delivery_report.delivery_report d ON d.delivery_id=r.delivery_id
                WHERE r.report_id=:record AND r.reported_on<=:cutoff AND d.delivery_date<=:cutoff
                    AND d.scope_id=:scope AND d.ad_id=:ad
            """, args).fetchone()
            if not visible:
                errors.append("raw_report_ownership_or_cutoff")
    return errors


def _sample_expectations(dataset):
    with (dataset.root / "sample_output.csv").open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != CSV_HEADER:
            raise ValueError("Unexpected worked CSV header")
        return {r["case_id"]: r for r in reader}


def _sample_matches(result, row, question):
    expected = json.loads(row["allocations_json"], parse_float=Decimal)
    observed = [a.published_fields() for a in result.allocations]
    as_key = lambda item: (item["scope"]["scope_id"], item["ad_variant_id"], item["allocation_usd"])
    asks_order = bool(expected and any(phrase in question.casefold() for phrase in (
        "spending order", "order in which", "which booking to call first",
    )))
    eligible, actual = list(map(as_key, expected)), list(map(as_key, observed))
    return (result.unallocated_usd == Decimal(row["unallocated_budget_usd"]) and
            (eligible == actual if asks_order else sorted(eligible) == sorted(actual)))


def _percentiles(samples):
    ordered = sorted(x / 1_000_000 for x in samples)
    return {"median_ms": round(median(ordered), 3),
            "p95_ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 3),
            "max_ms": round(ordered[-1], 3)}


def run(dataset, out):
    expected = _sample_expectations(dataset)
    timings = defaultdict(list)
    summary = {}
    optimizer = BudgetOptimizer()
    started = perf_counter_ns()
    with open_evidence(dataset) as reader, closing(_source_sqlite(dataset)) as raw:
        for mode in InputMode:
            registry = load_cases(dataset, mode=mode)
            evidence = EvidenceTools(dataset, reader, registry)
            counts = Counter()
            for context in registry:
                request = context.request
                bound = evidence.bind(context, authorized_rollout_on=rollout_date(context))
                first = execute_rollout(bound, optimizer)
                outcome = first.result
                before = perf_counter_ns()
                problem = compile_problem(first.inputs)
                timings["normalized_candidate_model"].append(perf_counter_ns() - before)
                raw_errors = _raw_errors(raw, context, first)
                raw_reconciliation = raw_errors.count("raw_budget_reconciliation")
                cases_with_reconciliation = not 0 <= outcome.unallocated_usd <= request.budget_usd or (
                    sum((allocation.amount_usd for allocation in outcome.allocations), outcome.unallocated_usd)
                    != request.budget_usd
                )
                repeated = execute_rollout(evidence.bind(context, authorized_rollout_on=rollout_date(context)), optimizer)
                repeat_matches = result_digest(repeated.result) == result_digest(outcome)
                trace = first.trace()
                blocked = any(any(marker in x.reason for marker in (
                    "clearance", "placement_approval", "missing", "unresolved", "unverified",
                    "capacity_unit_unknown", "unavailable",
                )) for x in first.exclusions())
                counts.update({
                    "cases": 1, outcome.status: 1, "funded": int(bool(outcome.allocations)),
                    "verified_zero_spend": int(first.verified and not outcome.allocations),
                    "unsupported_without_funding": int(blocked and not outcome.allocations),
                    "some_candidates_with_unresolved_evidence": int(blocked),
                    "verification_failures": int(bool(first.violations)),
                    "constraint_or_provenance_errors": len(raw_errors) - raw_reconciliation,
                    "reconciliation_errors": int(cases_with_reconciliation),
                    "repeat_mismatch": int(not repeat_matches),
                })
                for status in ("independent_exhaustive_oracle", "independent_laminar_exchange",
                               "independent_feasibility_only"):
                    if status in outcome.diagnostics:
                        counts[status] += 1
                matches = None
                if mode is InputMode.SAMPLE:
                    matches = _sample_matches(outcome, expected[request.case_id], request.question)
                    counts["worked_match"] += int(matches)
                timings["source_packet_and_authorization"].append(first.candidate_ns)
                timings["optimizer_api"].append(first.solve_ns)
                timings["independent_verifier"].append(first.verify_ns)
                print(exact_json({
                    "mode": mode, "case_id": request.case_id, "unsupported_evidence": blocked,
                    "raw_errors": raw_errors, "worked_match": matches, "repeat_matches": repeat_matches,
                    "choice_count": len(problem.choices), **trace,
                }), file=out)
            summary[mode] = dict(counts)
    summary["elapsed_seconds_with_repeat_and_raw_checks"] = round((perf_counter_ns() - started) / 1e9, 3)
    summary["timings"] = {k: _percentiles(v) for k, v in timings.items()}
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", required=True, type=Path)
    parser.add_argument("--trace-jsonl", required=True, type=Path)
    args = parser.parse_args()
    dataset = Dataset(args.dataset_root)
    if args.trace_jsonl.resolve().is_relative_to(dataset.root):
        parser.error("Trace destination must be outside released inputs")
    with args.trace_jsonl.open("x", encoding="utf-8", newline="\n") as out:
        report = run(dataset, out)
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(any(case.get("worked_match", 37) != 37 or case["constraint_or_provenance_errors"] or
                   case["reconciliation_errors"] or case["repeat_mismatch"] or case["verification_failures"]
                   for case in (report["sample"], report["scored"])))


if __name__ == "__main__":
    raise SystemExit(main())
