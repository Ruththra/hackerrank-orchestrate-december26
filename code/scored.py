"""Run the authorized scored cohort with atomic case checkpoints."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import asdict, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import file_digest, sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic

from agent.config import load_environment
from agent.creative import LocalCreativeService
from agent.evidence import Dataset, EvidenceError, open_evidence, release_identity
from agent.experiments import LocalExperimentService
from agent.multimodal import MediaObservationCache
from agent.optimizer import BudgetOptimizer
from agent.provider import ModelError, ProviderConfig, parse_json
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Limits
from agent.stage5 import INSPECT, PEER_INSPECT, Stage5Services
from agent.synthesis import CSV_HEADER
from agent.tools import EvidenceTools
from checkpoints import Checkpoints
from evaluation.evaluator import Evaluator, Finding, Verdict
from evaluation.raw import open_raw
from evaluation.reports import write_reports
from evaluation.semantic import SelectiveJudge
from scored_providers import MEDIA_MODEL, ScoredFireworks, ScoredGemini, ScoredJudge

PILOT = ("case_249", "case_305", "case_433")
CORRECTION_RESERVE_SECONDS = 60


def runtime_identity():
    root = Path(__file__).resolve().parent
    digest = sha256()
    files = [p for p in root.glob("*.py")]
    for folder in ("agent", "evaluation", "prompts"):
        files.extend(p for p in (root / folder).iterdir() if p.is_file() and p.suffix in (".py", ".json", ".md")
                     and p.name not in ("usage_report.md", "evaluation.md"))
    for path in sorted(files):
        with path.open("rb") as stream:
            digest.update(path.relative_to(root).as_posix().encode() + b"\0" + file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def genuine(trace):
    return trace["provider"] == "fireworks" and any(
        event["type"] == "provider_attempt" and event["attempt"].get("response_id")
        and event["attempt"].get("usage") is not None and event["attempt"].get("error") is None
        for event in trace["events"]
    )


def best_records(db):
    candidates = {}
    for case, _, record in db.records():
        if record is not None:
            candidates.setdefault(case, []).append(record)
    selected, superseded = {}, []
    rank = {"FAIL": 0, "REVIEW": 1, "PASS": 2}
    for case, attempts in candidates.items():
        winner = max(range(len(attempts)), key=lambda i: (rank[attempts[i]["status"]], i))
        selected[case] = attempts[winner]
        superseded.extend(record for i, record in enumerate(attempts) if i != winner)
    return selected, superseded


def pilot_checks(selected):
    records = [selected[k] for k in PILOT if k in selected and selected[k]["status"] != "FAIL"]
    media = set()
    for record in records:
        for event in record["wire"]["run"]["events"]:
            if event.get("name") in (INSPECT, PEER_INSPECT) and event.get("status") == "observed" and any(
                a.get("usage") and a.get("error") is None
                and (a.get("response_id") or a.get("response_model") == MEDIA_MODEL)
                for a in event.get("provider_attempts", ())
            ):
                media.add("video" if event["preview"].get("window") else "image")
    compared = any(c["status"] == "analyzed" for r in records for c in r["wire"]["run"]["decision"]["comparisons"])
    proposed = any(c["status"] == "proposed" and "estimated_cost_usd" in c
                   for r in records for c in r["wire"]["run"]["decision"]["comparisons"])
    return {"image": "image" in media, "video": "video" in media, "comparison": compared,
            "priced_experiment": proposed,
            "allocation": any(r["wire"]["run"]["decision"]["allocations"] for r in records),
            "all_pilot_cases_valid": len(records) == len(PILOT)}


def run_case(context, attempt, *, dataset, registry, db, config, env, deadline, semantic, cache, previous):
    case = context.request.case_id
    remaining = (deadline - datetime.now(UTC)).total_seconds() - CORRECTION_RESERVE_SECONDS
    limits = replace(Limits(), duration_seconds=min(150, remaining), model_calls=12 if attempt > 1 else 10,
                     provider_attempts=14 if attempt > 1 else 12, context_bytes=64_000 if attempt > 1 else 48_000)
    with open_evidence(dataset) as reader, open_raw(dataset) as raw:
        model = ScoredFireworks(config, checkpoints=db, case=case, attempt=attempt, env=env)
        media = ScoredGemini(checkpoints=db, case=case, attempt=attempt, api_key=env["GEMINI_API_KEY"])
        services = Stage5Services(LocalCreativeService(client=media, cache=cache, dataset=dataset),
                                  LocalExperimentService())
        previous_failures = tuple(f["detail"][:320] for f in (previous or {}).get("findings", ())
                                  if f["severity"] == "fail" or f["code"] in
                                  ("blocked_trial_explanation_unverified", "unverified_arm_pooling"))[:4]
        result = CaseAgent(EvidenceTools(dataset, reader, registry), model, limits=limits,
                           optimizer=BudgetOptimizer(), stage5=services).run(context, prior_findings=previous_failures)
        wire = parse_json(result.to_json())
        row = result.decision.csv_record() if result.decision else None
        judge = (SelectiveJudge(ScoredJudge(config, checkpoints=db, case=case, attempt=attempt, env=env),
                               authorized=True, max_calls=1) if semantic and row and genuine(wire["run"])
                 and (deadline - datetime.now(UTC)).total_seconds() > 90 else None)
        evaluator = Evaluator(raw, dataset, reader=reader, registry=registry, judge=judge)
        proved = evaluator.evaluate(context, row, wire["run"])
        if not genuine(wire["run"]):
            proved = Verdict(case, (*proved.findings, Finding(
                "fail", "Evidence", "genuine_reasoning_missing", "No successful native provider response was recorded."
            )))
        return {"wire": wire, "row": row, "status": proved.status, "findings": [asdict(f) for f in proved.findings],
                "judge": {"provider": config.provider, "model": config.model, "calls": judge.calls,
                          "attempts": [asdict(a) for a in judge.attempts], "results": judge.results}
                         if judge and judge.calls else None}


def audit_completed(dataset, registry, db):
    originals = db.records(original=True)
    with open_evidence(dataset) as reader, open_raw(dataset) as raw:
        evaluator = Evaluator(raw, dataset, reader=reader, registry=registry)
        for case, attempt, prior in originals:
            if prior is None:
                continue
            trace = prior["wire"]["run"]
            if prior["row"] is None or not genuine(trace):
                continue
            stored = prior["row"]
            row = {name: stored[name] for name in CSV_HEADER} if set(stored) == set(CSV_HEADER) else stored
            reviewed = evaluator.evaluate(registry.case(case), row, trace)
            fresh = list(reviewed.findings)
            rejected = [Finding(**f) for f in prior["findings"] if f["code"] == "semantic_contradiction"]
            if rejected and reviewed.status != "FAIL":
                checks = (prior.get("judge") or {}).get("results", ())
                anchored = {check["reason"] for check in checks if check.get("checked_status") == "fail"}
                for finding in rejected:
                    fresh.append(finding if finding.detail in anchored else Finding(
                        "review", "Reasoning", "semantic_conflict_unverified",
                        "The judge raised a concern without verified claim and source excerpts. " + finding.detail,
                    ))
            elif prior.get("judge") and prior["status"] == "PASS":
                fresh = [f for f in fresh if f.code != "semantic_review_pending"]
            verdict = Verdict(case, tuple(sorted(set(fresh))))
            db.record_audit(case, attempt, {**prior, "status": verdict.status,
                                          "findings": [asdict(f) for f in verdict.findings],
                                          "audit_original_status": prior["status"],
                                          "audit_original_findings": prior["findings"]})


def write_final(output, evaluation, registry, dataset, selected, superseded):
    if output.exists() or evaluation.exists():
        raise ValueError("Final output and evaluation destinations must be fresh")
    cases = [context.request.case_id for context in registry]
    if len(cases) != 500 or set(cases) != set(selected) or any(
        selected[case]["status"] == "FAIL" or not genuine(selected[case]["wire"]["run"]) for case in cases
    ):
        raise ValueError("Final publication requires 500 independently checked genuine plans and no hard failures")
    output.parent.mkdir(parents=True, exist_ok=True)
    evaluation.parent.mkdir(parents=True, exist_ok=True)
    verdicts = tuple(Verdict(case, tuple(Finding(**f) for f in selected[case]["findings"])) for case in cases)
    traces = {case: selected[case]["wire"]["run"] for case in cases}
    with TemporaryDirectory(dir=evaluation.parent, prefix=".scored-") as stage:
        base = Path(stage)
        reports = base / "evaluation"
        write_reports(reports, verdicts, traces, cohort="scored · genuine Stage 7 run",
                      release_id=dataset.release_id, superseded=[r["wire"]["run"] for r in superseded],
                      judge_records=[r["judge"] for r in [*selected.values(), *superseded] if r.get("judge")])
        with (reports / "independent_findings.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
            for case in cases:
                record = selected[case]
                stream.write(exact_json({"case_id": case, "status": record["status"], "findings": record["findings"],
                                         "judge": record.get("judge"),
                                         "superseded_findings": record.get("audit_original_findings")}) + "\n")
        with (reports / "scored_traces.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
            for case in cases:
                stream.write(exact_json(selected[case]["wire"]) + "\n")
        if superseded:
            with (reports / "superseded_traces.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
                for record in superseded:
                    stream.write(exact_json(record) + "\n")
        reports.rename(evaluation)
    with TemporaryDirectory(dir=output.parent, prefix=".scored-csv-") as stage:
        staged = Path(stage) / "result.csv"
        with staged.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=CSV_HEADER, lineterminator="\n")
            writer.writeheader()
            writer.writerows(selected[case]["row"] for case in cases)
        staged.rename(output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--deadline", required=True, help="ISO-8601 live deadline with timezone.")
    parser.add_argument("--max-cost-usd", type=Decimal, required=True)
    parser.add_argument("--authorize-fireworks-and-gemini", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--pilot", action="store_true")
    action.add_argument("--all-scored", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--repair-case", action="append", default=[],
                        help="After a demonstrated fix, allow one last attempt for a named case with a material defect.")
    parser.add_argument("--audit-only", action="store_true",
                        help="Verify saved cases offline and publish only when all cases have no hard failures.")
    parser.add_argument("--semantic-review", action="store_true",
                        help="Use at most one selective Fireworks judge call per scored case.")
    parser.add_argument("--output-csv", type=Path, default=Path("output.csv"))
    parser.add_argument("--evaluation-dir", type=Path, default=Path("evaluation"))
    args = parser.parse_args(argv)
    if args.repair_case and (not args.retry_failed or not args.all_scored or args.audit_only
                             or len(set(args.repair_case)) != len(args.repair_case)):
        parser.error("Targeted repair requires distinct scored cases and --all-scored --retry-failed")
    if args.audit_only and (args.pilot or args.retry_failed or args.semantic_review):
        parser.error("Offline audit applies to saved scored cases without provider options")
    if not args.audit_only and not args.authorize_fireworks_and_gemini:
        parser.error("Explicit authorization for both provider destinations is required")
    if not args.max_cost_usd.is_finite() or args.max_cost_usd <= 0 or not 1 <= args.workers <= 12:
        parser.error("Provide a finite positive cost allowance and 1–12 workers")
    try:
        start = monotonic()
        implementation = runtime_identity()
        deadline = datetime.fromisoformat(args.deadline)
        if deadline.tzinfo is None or (not args.audit_only and
            (deadline - datetime.now(UTC)).total_seconds() <= CORRECTION_RESERVE_SECONDS):
            raise ValueError("The authorized deadline is missing or too close to begin")
        dataset = Dataset(args.dataset_root.resolve())
        dataset = Dataset(dataset.root, release_identity(dataset, sample=False))
        directory, output, evaluation = (p.resolve() for p in (args.run_dir, args.output_csv, args.evaluation_dir))
        if any(path.is_relative_to(dataset.root) for path in (directory, output, evaluation)):
            raise ValueError("Run artifacts must be outside the dataset")
        if args.all_scored and (output.exists() or evaluation.exists()):
            raise ValueError("Use fresh final artifact paths")
        env = load_environment()
        if not args.audit_only and not all(env.get(key) for key in ("FIREWORKS_API_KEY", "GEMINI_API_KEY")):
            raise ValueError("Both authorized provider credentials must be configured")
        config = ProviderConfig.from_env(env)
        if config.provider != "fireworks":
            raise ValueError("The authorized scored reasoning provider is Fireworks")
        registry = load_cases(dataset, mode=InputMode.SCORED)
        if len(registry) != 500:
            raise ValueError("The scored release must contain 500 cases")
        if args.audit_only and not (directory / "cases.sqlite").is_file():
            raise ValueError("No production checkpoint available to audit")
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / ".lock").open("a") as lock:
            flock(lock, LOCK_EX | LOCK_NB)
            identity = {"release": dataset.release_id, "checkpoint_schema": 1,
                        "model": config.model, "media_model": MEDIA_MODEL}
            db = Checkpoints(directory / "cases.sqlite", identity, args.max_cost_usd)
            try:
                if not args.audit_only and args.all_scored and not all(pilot_checks(best_records(db)[0]).values()):
                    raise ValueError("Run the representative live pilot and resolve its failed checks first")
                previous = best_records(db)[0] if args.retry_failed else {}
                if args.repair_case and any(
                    previous.get(case, {}).get("status") != "FAIL"
                    and not any(f["code"] in ("blocked_trial_explanation_unverified", "unverified_arm_pooling")
                                for f in previous.get(case, {}).get("findings", ()))
                    for case in args.repair_case
                ):
                    raise ValueError("Targeted repair requires an independently documented material finding")
                work = ([registry.case(case) for case in (PILOT if args.pilot else args.repair_case)]
                        if args.pilot or args.repair_case else list(registry))
                stop = Event()
                cache = MediaObservationCache(directory / "media-cache.json")

                def execute(context):
                    if stop.is_set() or (deadline - datetime.now(UTC)).total_seconds() <= CORRECTION_RESERVE_SECONDS + 5:
                        return
                    key = context.request.case_id
                    targeted = key in args.repair_case
                    if previous.get(key, {}).get("status") in ("PASS", "REVIEW") and not targeted:
                        return
                    attempt = db.claim(key, args.retry_failed,
                                       max_attempts=3 if key in PILOT or targeted else 2, targeted=targeted)
                    if attempt is None:
                        return
                    record = run_case(context, attempt, dataset=dataset, registry=registry, db=db,
                                      config=config, env=env, deadline=deadline, semantic=args.semantic_review,
                                      cache=cache, previous=previous.get(key))
                    record["runtime"] = implementation
                    db.finish(key, attempt, record)
                    error = record["wire"]["run"].get("error")
                    if error in ("authorized_cost_limit", "provider_usage_exceeded_reservation", "http_401", "http_403"):
                        stop.set()
                    print(f"{key} {record['status']}" + (f" ({error})" if error else ""), flush=True)

                if args.audit_only:
                    released = db.reconcile_gemini_http_rejections()
                    if released:
                        print(f"Reconciled {released} recorded nonbillable Gemini HTTP responses.", flush=True)
                    audit_completed(dataset, registry, db)
                else:
                    with ThreadPoolExecutor(max_workers=args.workers) as pool:
                        for _ in pool.map(execute, work):
                            pass
                selected, superseded = best_records(db)
                estimate, held = db.spending()
                summary = {"missing_cases": 500 - len(selected), "verdicts": Counter(record["status"] for record in selected.values()),
                           "genuine_scored": sum(genuine(r["wire"]["run"]) and r["row"] is not None
                                                 for r in selected.values()),
                           "pilot": pilot_checks(selected), "estimated_usd": estimate, "reserved_usd": held,
                           "elapsed_seconds": Decimal(f"{monotonic() - start:.3f}")}
                print(exact_json(summary))
                if args.pilot:
                    return int(not all(summary["pilot"].values()))
                if len(selected) != 500 or summary["verdicts"]["FAIL"]:
                    partial = directory / "diagnostics"
                    partial.mkdir(exist_ok=True)
                    final_records = {case: record["wire"]["run"] for case, record in selected.items()}
                    verdicts = [Verdict(c.request.case_id, tuple(Finding(**f) for f in selected[c.request.case_id]["findings"]))
                                if c.request.case_id in selected else Verdict(c.request.case_id, (Finding(
                                    "fail", "Decision", "missing_plan", "The scored request has no execution checkpoint."
                                ),)) for c in registry]
                    from evaluation.reports import render_usage, render_verdicts

                    (partial / "evaluation.md").write_text(
                        render_verdicts(verdicts, cohort="scored · incomplete, local diagnostics",
                                        release_id=dataset.release_id), encoding="utf-8")
                    (partial / "usage_report.md").write_text(
                        render_usage(final_records, cohort="scored · incomplete, local diagnostics", total_cases=500,
                                     superseded=[r["wire"]["run"] for r in superseded],
                                     judge_records=[r["judge"] for r in [*selected.values(), *superseded] if r.get("judge")]),
                        encoding="utf-8")
                    return 1
                write_final(output, evaluation, registry, dataset, selected, superseded)
                return int(summary["verdicts"]["REVIEW"] > 0)
            finally:
                db.db.close()
    except (EvidenceError, InvalidOperation, OSError, ModelError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"Stage 7 stopped: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
