"""Run Stage 3 development cases and emit one runtime trace record per case."""

import argparse
from contextlib import nullcontext
from hashlib import file_digest, sha256
from pathlib import Path
import sys

from agent.evidence import Database, Dataset, EvidenceError, open_evidence
from agent.provider import ModelError, OpenAIModel, ProviderConfig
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
    parser.add_argument("--model-calls", type=int, default=Limits.model_calls)
    parser.add_argument("--total-tokens", type=int, default=Limits.total_tokens)
    parser.add_argument("--duration-seconds", type=float, default=Limits.duration_seconds)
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
        if output and output.is_relative_to(args.dataset_root.resolve()):
            parser.error("Trace path must be outside the released dataset")
        limits = Limits(model_calls=args.model_calls, total_tokens=args.total_tokens, duration_seconds=args.duration_seconds)
        model = OpenAIModel(ProviderConfig.from_env())
        trace_file = output.open("x", encoding="utf-8", newline="\n") if output else nullcontext(sys.stdout)
        failed = False
        with trace_file as file, open_evidence(dataset) as reader:
            agent = CaseAgent(EvidenceTools(dataset, reader, registry), model, limits=limits)
            for context in contexts:
                result = agent.run(context)
                print(result.to_json(), file=file, flush=True)
                failed |= result.status is Completion.FAILED
    except ModelError as exc:
        print(f"Stage 3 provider error: {exc}", file=sys.stderr)
        return 2
    except (EvidenceError, KeyError, OSError, ValueError):
        print("Stage 3 setup error. Check the data root, selected case IDs, provider settings and trace destination.",
              file=sys.stderr)
        return 2
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
