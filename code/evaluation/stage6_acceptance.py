"""Deterministic evaluator coverage using release examples and host-only scored fixtures."""

import argparse
from collections import Counter
import csv
from decimal import Decimal
from pathlib import Path
from time import monotonic

from agent.creative import LocalCreativeService
from agent.evidence import Dataset, open_evidence, release_identity
from agent.experiments import LocalExperimentService
from agent.model_tools import project
from agent.optimizer import BudgetOptimizer
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.rollout import rollout_date
from agent.stage5 import Stage5Services, apply_rollout, routes
from agent.synthesis import CSV_HEADER, Draft, Ledger, Preview, Requirement, materialize
from agent.tools import EvidenceTools, ToolName

from .evaluator import Evaluator
from .raw import open_raw
from .reports import write_reports
from .schema import read_rows


def fixtures(dataset, registry, reader, *, contexts=None):
    evidence = EvidenceTools(dataset, reader, registry)
    optimizer = BudgetOptimizer()
    services = Stage5Services(LocalCreativeService(dataset=dataset), LocalExperimentService())
    for context in registry if contexts is None else contexts:
        case = evidence.bind(context, authorized_rollout_on=rollout_date(context))
        rollout = apply_rollout(case, optimizer)
        if not rollout.verified:
            raise ValueError(f"Fixture optimizer failed for {context.request.case_id}")
        ledger = Ledger()
        capability = routes(context.request.question, rollout.inputs.constraints)
        requirements = []
        if capability["experiment"]:
            requirements.append(Requirement("unpriced_test", context.request.question))
        recorded = case.call(ToolName.COMPARISONS, {})
        if recorded.error is None:
            ledger.add("fixture", Preview(recorded, project(recorded, context)))
        if ledger.comparisons:
            requirements.append(Requirement("observed_comparison", context.request.question))
        ledger.add_rollout(rollout, requirements)
        creative, proposals, summaries, sources, _, findings = services.complete(case, rollout, ledger, requirements)
        ledger.stage5_creative, ledger.stage5_comparisons = creative, proposals
        ledger.stage5_summaries, ledger.stage5_sources, ledger.stage5_findings = summaries, sources, findings
        for ref in sources:
            ledger.sources.setdefault(ref.source_id, ref)
        decision = materialize(Draft((), (), (), tuple(findings), ()), ledger, context)
        yield context, decision.csv_record(), capability


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args()
    dataset = Dataset(args.dataset_root.resolve())
    directory = args.report_dir.resolve()
    if directory.is_relative_to(dataset.root):
        parser.error("Report directory must be outside the release")
    directory.mkdir(parents=True, exist_ok=False)
    summary = {}
    started = monotonic()
    for mode in InputMode:
        dataset = Dataset(dataset.root, release_identity(dataset, sample=mode == InputMode.SAMPLE))
        registry = load_cases(dataset, mode=mode)
        with open_raw(dataset) as db, open_evidence(dataset) as reader:
            evaluator = Evaluator(db, dataset, reader=reader, registry=registry)
            if mode == InputMode.SAMPLE:
                rows = read_rows(dataset.root / "sample_output.csv", {c.request.case_id for c in registry})
                entries = ((context, rows[context.request.case_id], {}) for context in registry)
            else:
                entries = fixtures(dataset, registry, reader)
            verdicts = []
            capabilities = Counter()
            with (directory / f"{mode}-plans.csv").open("x", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=CSV_HEADER, lineterminator="\n")
                writer.writeheader()
                for context, row, capability in entries:
                    verdicts.append(evaluator.evaluate(context, row, require_trace=False))
                    capabilities.update(name for name, selected in capability.items() if selected)
                    writer.writerow(row)
        write_reports(directory / mode, verdicts, {}, cohort=f"{mode} · offline development fixtures",
                      release_id=dataset.release_id)
        summary[mode] = {"cases": len(verdicts), "statuses": Counter(v.status for v in verdicts),
                         "findings": Counter(f.code for v in verdicts for f in v.findings),
                         "routes": capabilities}
    summary["elapsed_seconds"] = Decimal(f"{monotonic() - started:.3f}")
    (directory / "summary.json").write_text(exact_json(summary) + "\n", encoding="utf-8")
    print(exact_json(summary))
    return int(any(summary[mode]["statuses"]["FAIL"] for mode in InputMode))


if __name__ == "__main__":
    raise SystemExit(main())
