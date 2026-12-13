"""Run Stage 3 development cases and emit one runtime trace record per case."""

import argparse
from contextlib import ExitStack, nullcontext
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys

from agent.config import load_environment
from agent.evidence import Dataset, EvidenceError, open_evidence, release_identity
from agent.gemini import GeminiModel
from agent.provider import FireworksModel, ModelError, OpenAIModel, ProviderConfig, parse_json
from agent.optimizer import BudgetOptimizer
from agent.creative import LocalCreativeService
from agent.experiments import LocalExperimentService
from agent.multimodal import GeminiMultimodalClient, MediaObservationCache
from agent.stage5 import Stage5Services
from agent.synthesis import CSV_HEADER
from agent.provenance import exact_json
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Completion, Limits
from agent.tools import EvidenceTools

from evaluation.correction import evaluate_with_correction
from evaluation.evaluator import Evaluator
from evaluation.main import semantic_arguments, semantic_judge
from evaluation.raw import open_raw
from evaluation.reports import write_reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--mode", choices=tuple(InputMode), default=InputMode.SAMPLE)
    cases = parser.add_mutually_exclusive_group(required=True)
    cases.add_argument("--case-id", action="append")
    cases.add_argument("--all-samples", action="store_true")
    parser.add_argument("--trace-jsonl", type=Path, help="Create a new trace file, or write JSONL to stdout by default.")
    parser.add_argument("--stage3-only", action="store_true", help="Run the historical reasoning-only development path.")
    parser.add_argument("--stage4-only", action="store_true", help="Run without creative and trial services.")
    parser.add_argument("--live-media", action="store_true", help="Enable Gemini inspection of released media.")
    parser.add_argument("--media-cache", type=Path, help="Optional intrinsic observation cache outside the dataset.")
    parser.add_argument("--media-calls", type=int, default=Limits.media_calls, help="Maximum new inspections per case.")
    parser.add_argument("--output-csv", type=Path, help="Write validated selected-case results to a new CSV.")
    parser.add_argument("--evaluation-dir", type=Path, help="Write independent verdict and usage reports.")
    parser.add_argument("--correction-trace-jsonl", type=Path,
                        help="Authorize one evaluator-triggered regeneration per failed case and retain superseded runs.")
    semantic_arguments(parser)
    parser.add_argument("--model-calls", type=int, default=Limits.model_calls)
    parser.add_argument("--corrections", type=int, default=Limits.corrections)
    parser.add_argument("--total-tokens", type=int, default=Limits.total_tokens)
    parser.add_argument("--context-bytes", type=int, default=Limits.context_bytes)
    parser.add_argument("--preview-bytes", type=int, default=Limits.preview_bytes)
    parser.add_argument("--duration-seconds", type=float, default=Limits.duration_seconds)
    parser.add_argument("--max-estimated-cost-usd", help="Per-run Fireworks spend allowance.")
    args = parser.parse_args(argv)
    if args.all_samples and args.mode != InputMode.SAMPLE:
        parser.error("--all-samples requires sample mode")
    if args.case_id and len(set(args.case_id)) != len(args.case_id):
        parser.error("Specify each case ID only once")
    if (args.correction_trace_jsonl or args.authorize_semantic_provider or args.semantic_max_calls) and not args.evaluation_dir:
        parser.error("Evaluator correction and semantic checks require --evaluation-dir")
    try:
        mode = InputMode(args.mode)
        dataset = Dataset(args.dataset_root.resolve())
        dataset = Dataset(dataset.root, release_identity(dataset, sample=mode == InputMode.SAMPLE))
        registry = load_cases(dataset, mode=mode)
        contexts = list(registry) if args.all_samples else [registry.case(key) for key in args.case_id]
        if args.mode == InputMode.SCORED and len(contexts) == len(registry):
            parser.error("The Stage 3 entry point runs individual development cases")
        output = args.trace_jsonl.resolve() if args.trace_jsonl else None
        csv_path = args.output_csv.resolve() if args.output_csv else None
        evaluation_dir = args.evaluation_dir.resolve() if args.evaluation_dir else None
        correction_path = args.correction_trace_jsonl.resolve() if args.correction_trace_jsonl else None
        report_files = tuple(evaluation_dir / name for name in ("evaluation.md", "usage_report.md")) if evaluation_dir else ()
        if any(path.exists() for path in report_files):
            parser.error("Use a fresh evaluation report directory")
        if any(path and path.resolve().is_relative_to(dataset.root)
               for path in (output, csv_path, args.media_cache, evaluation_dir, correction_path)):
            parser.error("Output and cache paths must be outside the released dataset")
        generated = [path for path in (output, csv_path, correction_path, *report_files) if path is not None]
        if len(set(generated)) != len(generated) or any(path.exists() for path in generated):
            parser.error("Use distinct new paths for the traces, CSV and reports")
        limits = Limits(model_calls=args.model_calls, corrections=args.corrections, total_tokens=args.total_tokens,
                        context_bytes=args.context_bytes, preview_bytes=args.preview_bytes,
                        duration_seconds=args.duration_seconds, media_calls=args.media_calls)
        env = load_environment()
        config = ProviderConfig.from_env(env)
        if config.provider == "fireworks":
            max_cost = None if args.max_estimated_cost_usd is None else Decimal(args.max_estimated_cost_usd)
            model = FireworksModel(config, env=env, max_estimated_cost_usd=max_cost)
        else:
            if args.max_estimated_cost_usd is not None:
                parser.error("--max-estimated-cost-usd applies only to Fireworks")
            adapter = GeminiModel if config.provider == "gemini" else OpenAIModel
            model = adapter(config, env=env)
        judge = semantic_judge(args, model=model)
        failed = False
        hard_failed = False
        records, verdicts, superseded = [], [], []
        traces = {}
        with ExitStack() as resources:
            trace_file = resources.enter_context(output.open("x", encoding="utf-8", newline="\n")
                                                 if output else nullcontext(sys.stdout))
            reader = resources.enter_context(open_evidence(dataset))
            correction_file = (resources.enter_context(correction_path.open("x", encoding="utf-8", newline="\n"))
                               if correction_path else None)
            evaluator = Evaluator(resources.enter_context(open_raw(dataset)), dataset, reader=reader,
                                  registry=registry, judge=judge) if evaluation_dir else None
            optimizer = None if args.stage3_only else BudgetOptimizer()
            stage5 = None
            if optimizer is not None and not args.stage4_only:
                client = (GeminiMultimodalClient(model=env.get("ORCHESTRATE_MEDIA_MODEL", "gemini-3-flash-preview"),
                                                api_key=env.get("GEMINI_API_KEY"), max_attempts=1,
                                                timeout_seconds=25) if args.live_media else None)
                stage5 = Stage5Services(LocalCreativeService(client=client,
                                                            cache=MediaObservationCache(args.media_cache),
                                                            dataset=dataset), LocalExperimentService())
            agent = CaseAgent(EvidenceTools(dataset, reader, registry), model, limits=limits, optimizer=optimizer,
                              stage5=stage5)
            for context in contexts:
                result = agent.run(context)
                serialized = result.to_json()
                row = result.decision.csv_record() if result.decision else None
                if evaluator:
                    original = parse_json(serialized)

                    def regenerate(current, verdict):
                        if result.error and result.error not in {
                            "provider_network_error", "provider_http_429", "provider_http_500", "provider_http_502",
                            "provider_http_503", "provider_http_504",
                        }:
                            return None
                        retry = agent.run(current)
                        replacement = parse_json(retry.to_json())["run"]
                        return retry.decision.csv_record() if retry.decision else None, replacement

                    checked = evaluate_with_correction(evaluator, context, row, original["run"],
                                                       regenerate=regenerate if correction_file else None)
                    row = checked.row
                    traces[result.case_id] = checked.trace
                    verdicts.append(checked.verdict)
                    failed |= checked.verdict.status != "PASS"
                    hard_failed |= checked.verdict.status == "FAIL"
                    if checked.replacement_trace:
                        discarded = original["run"] if checked.trace != original["run"] else checked.replacement_trace
                        superseded.append(discarded)
                        print(exact_json({"trace_schema": original["trace_schema"], "run": discarded,
                                          "correction_outcome": checked.outcome,
                                          "original_findings": checked.original.findings}),
                              file=correction_file, flush=True)
                        serialized = exact_json({"trace_schema": original["trace_schema"], "run": checked.trace})
                else:
                    hard_failed |= result.status is Completion.FAILED
                print(serialized, file=trace_file, flush=True)
                if row:
                    records.append(row)
        if evaluation_dir:
            write_reports(evaluation_dir, verdicts, traces, cohort=f"{mode} · selected agent run",
                          release_id=dataset.release_id, judge=judge, superseded=superseded)
        if csv_path and not hard_failed:
            with csv_path.open("x", encoding="utf-8", newline="\n") as file:
                writer = csv.DictWriter(file, fieldnames=CSV_HEADER, lineterminator="\n")
                writer.writeheader()
                writer.writerows(records)
    except ModelError as exc:
        print(f"Stage 3 provider error: {exc}", file=sys.stderr)
        return 2
    except (EvidenceError, InvalidOperation, KeyError, OSError, ValueError):
        print("Stage 3 setup error. Check the data root, selected case IDs, provider settings and trace destination.",
              file=sys.stderr)
        return 2
    return int(failed or hard_failed)


if __name__ == "__main__":
    raise SystemExit(main())
