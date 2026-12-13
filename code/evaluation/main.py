"""Evaluate an official-format CSV and its matching run traces against the released data."""

import argparse
from pathlib import Path

from agent.config import load_environment
from agent.gemini import GeminiModel
from agent.evidence import Dataset, EvidenceError, open_evidence, release_identity
from agent.provider import FireworksModel, ModelError, OpenAIModel, ProviderConfig, parse_json
from agent.requests import InputMode, load_cases

from .evaluator import Evaluator
from .raw import open_raw
from .reports import write_reports
from .schema import read_rows
from .semantic import SelectiveJudge


def read_traces(path, expected):
    traces = {}
    if path is None:
        return traces
    with path.open(encoding="utf-8") as file:
        for line in file:
            record = parse_json(line)
            if (type(record) is not dict or record.get("trace_schema") not in ("stage3.1", "stage4.2", "stage5.2")
                    or type(run := record.get("run")) is not dict or type(run.get("case_id")) is not str
                    or type(run.get("events")) is not list or any(type(e) is not dict for e in run["events"])
                    or type(run.get("usage")) is not dict):
                raise ValueError("Unknown or malformed agent trace")
            identifier = run["case_id"]
            if identifier not in expected or identifier in traces:
                raise ValueError("Unknown or duplicate trace case")
            traces[identifier] = run
    return traces


def evaluate_run(dataset, registry, contexts, rows, traces, *, require_trace=True, judge=None):
    with open_raw(dataset) as raw, open_evidence(dataset) as reader:
        evaluator = Evaluator(raw, dataset, reader=reader, registry=registry, judge=judge)
        return tuple(evaluator.evaluate(context, rows.get(context.request.case_id),
                                        traces.get(context.request.case_id), require_trace=require_trace)
                     for context in contexts)


def semantic_arguments(parser):
    parser.add_argument("--authorize-semantic-provider", action="store_true",
                        help="Authorize sending bounded claim evidence to the configured provider.")
    parser.add_argument("--semantic-max-calls", type=int, default=0,
                        help="Maximum selective semantic model calls for this run.")


def semantic_judge(args, *, model=None):
    if bool(args.semantic_max_calls) != args.authorize_semantic_provider or args.semantic_max_calls < 0:
        raise ValueError("A positive semantic call limit and explicit provider authorization are both required")
    if args.semantic_max_calls == 0:
        return None
    if model is None:
        env = load_environment()
        config = ProviderConfig.from_env(env)
        adapter = {"fireworks": FireworksModel, "gemini": GeminiModel, "openai": OpenAIModel}[config.provider]
        model = adapter(config, env=env)
    return SelectiveJudge(model, authorized=True, max_calls=args.semantic_max_calls)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", required=True, type=Path)
    parser.add_argument("--mode", choices=tuple(InputMode), required=True)
    parser.add_argument("--output-csv", required=True, type=Path)
    parser.add_argument("--trace-jsonl", type=Path)
    parser.add_argument("--evaluation-dir", required=True, type=Path)
    parser.add_argument("--case-id", action="append", help="Limit evaluation to identified development cases.")
    parser.add_argument("--offline-fixtures", action="store_true", help="Label reports as development-only fixtures.")
    semantic_arguments(parser)
    args = parser.parse_args(argv)
    try:
        dataset = Dataset(args.dataset_root.resolve())
        directory = args.evaluation_dir.resolve()
        if directory.is_relative_to(dataset.root):
            raise ValueError("Report destination must be outside the release")
        mode = InputMode(args.mode)
        dataset = Dataset(dataset.root, release_identity(dataset, sample=mode == InputMode.SAMPLE))
        registry = load_cases(dataset, mode=mode)
        selected = set(args.case_id or ())
        contexts = [c for c in registry if not selected or c.request.case_id in selected]
        expected = {c.request.case_id for c in contexts}
        if selected - expected or len(selected) != len(args.case_id or ()):
            raise ValueError("Unknown or duplicate selected case")
        rows = read_rows(args.output_csv, expected)
        traces = read_traces(args.trace_jsonl, expected)
        if args.offline_fixtures and args.authorize_semantic_provider:
            raise ValueError("Use an agent run for authorized semantic provider verification")
        judge = semantic_judge(args)
        verdicts = evaluate_run(dataset, registry, contexts, rows, traces,
                                require_trace=not args.offline_fixtures, judge=judge)
        cohort = f"{mode} · " + ("development fixtures" if args.offline_fixtures else "agent run")
        write_reports(directory, verdicts, traces, cohort=cohort, release_id=dataset.release_id, judge=judge)
    except (EvidenceError, ModelError, OSError, ValueError) as error:
        parser.exit(2, f"Evaluation setup failed: {error}\n")
    return int(any(verdict.status != "PASS" for verdict in verdicts))


if __name__ == "__main__":
    raise SystemExit(main())
