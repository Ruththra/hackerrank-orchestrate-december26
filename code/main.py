"""Run Stage 3 development cases and emit one runtime trace record per case."""

import argparse
import csv
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from hashlib import file_digest, sha256
from pathlib import Path
import sys

from agent.config import load_environment
from agent.evidence import Database, Dataset, EvidenceError, open_evidence
from agent.gemini import GeminiModel
from agent.provider import FireworksModel, ModelError, OpenAIModel, ProviderConfig
from agent.optimizer import BudgetOptimizer
from agent.creative import LocalCreativeService
from agent.experiments import LocalExperimentService
from agent.multimodal import GeminiMultimodalClient, MediaObservationCache
from agent.stage5 import Stage5Services
from agent.synthesis import CSV_HEADER
from agent.requests import InputMode, load_cases
from agent.runtime import CaseAgent, Completion, Limits
from agent.tools import EvidenceTools


def _release_identity(dataset: Dataset, mode: InputMode) -> str:
    sources = [*(dataset.database_file(database) for database in Database), *dataset.brief_files(),
               dataset.request_csv(sample=mode is InputMode.SAMPLE)]
    digest = sha256()
    for source in sorted(sources, key=lambda item: item.relative_path):
        with source.path.open("rb") as file:
            digest.update(source.relative_path.encode() + b"\0" + file_digest(file, "sha256").digest())
    return "sha256:" + digest.hexdigest()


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
    try:
        mode = InputMode(args.mode)
        dataset = Dataset(args.dataset_root)
        dataset = Dataset(dataset.root, _release_identity(dataset, mode))
        registry = load_cases(dataset, mode=mode)
        contexts = list(registry) if args.all_samples else [registry.case(key) for key in args.case_id]
        if args.mode == InputMode.SCORED and len(contexts) == len(registry):
            parser.error("The Stage 3 entry point runs individual development cases")
        output = args.trace_jsonl.resolve() if args.trace_jsonl else None
        csv_path = args.output_csv.resolve() if args.output_csv else None
        if any(path and path.resolve().is_relative_to(dataset.root)
               for path in (output, csv_path, args.media_cache)):
            parser.error("Output and cache paths must be outside the released dataset")
        if output is not None and output == csv_path:
            parser.error("Use separate paths for the trace and CSV")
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
        trace_file = output.open("x", encoding="utf-8", newline="\n") if output else nullcontext(sys.stdout)
        failed = False
        records = []
        with trace_file as file, open_evidence(dataset) as reader:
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
                print(result.to_json(), file=file, flush=True)
                failed |= result.status is Completion.FAILED
                if csv_path and result.decision:
                    records.append(result.decision.csv_record())
        if csv_path and not failed:
            with csv_path.open("x", encoding="utf-8", newline="") as file:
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
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
