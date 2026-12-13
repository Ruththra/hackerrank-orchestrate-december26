"""Independently check the matching scored CSV, native traces and report coverage."""

import argparse
import re
from pathlib import Path

from agent.config import load_environment
from agent.evidence import Dataset, release_identity
from agent.provider import parse_json
from agent.requests import InputMode, load_cases
from evaluation.main import evaluate_run, read_traces
from evaluation.reports import render_usage
from evaluation.schema import read_rows
from scored import genuine


def check_credentials(paths):
    env = load_environment()
    secrets = [value.encode() for name, value in env.items() if name in (
        "FIREWORKS_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
    ) and len(value) >= 10]
    for path in paths:
        body = path.read_bytes()
        if any(secret in body for secret in secrets) or re.search(
            rb"-----BEGIN [A-Z ]*PRIVATE KEY-----", body
        ):
            raise ValueError(f"Credential material detected in {path.name}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--output-csv", type=Path, default=Path("output.csv"))
    parser.add_argument("--evaluation-dir", type=Path, default=Path("evaluation"))
    args = parser.parse_args(argv)
    dataset = Dataset(args.dataset_root.resolve())
    dataset = Dataset(dataset.root, release_identity(dataset, sample=False))
    registry = load_cases(dataset, mode=InputMode.SCORED)
    expected = {c.request.case_id for c in registry}
    trace_file = args.evaluation_dir / "scored_traces.jsonl"
    rows = read_rows(args.output_csv, expected)
    traces = read_traces(trace_file, expected)
    if len(expected) != 500 or set(rows) != expected or set(traces) != expected:
        parser.error("Expected exactly 500 matching scored case IDs in CSV and traces")
    if not all(map(genuine, traces.values())):
        parser.error("Native traces must contain successful genuine provider attempts")
    if b"\r" in args.output_csv.read_bytes():
        parser.error("The output has non-LF line endings")
    findings_file = args.evaluation_dir / "independent_findings.jsonl"
    findings = [parse_json(line) for line in findings_file.read_text(encoding="utf-8").splitlines()]
    recorded = (args.evaluation_dir / "evaluation.md").read_text(encoding="utf-8")
    reported = re.findall(r"^\| (case_\d+) \| [^|]+ \| [^|]+ \| [^|]+ \| (PASS|REVIEW|FAIL) \|", recorded, re.M)
    if (set(dict(reported)) != expected or len(reported) != len(expected)
            or len(findings) != len(expected) or dict(reported) != {f["case_id"]: f["status"] for f in findings}):
        parser.error("Verdict report has missing or duplicate case rows")
    usage = (args.evaluation_dir / "usage_report.md").read_text(encoding="utf-8")
    discarded = args.evaluation_dir / "superseded_traces.jsonl"
    superseded = [parse_json(line) for line in discarded.read_text(encoding="utf-8").splitlines()] if discarded.exists() else []
    rebuilt_usage = render_usage(traces, cohort="scored · genuine Stage 7 run", total_cases=500,
                                 superseded=[r["wire"]["run"] for r in superseded],
                                 judge_records=[r["judge"] for r in [*findings, *superseded] if r.get("judge")])
    if usage != rebuilt_usage:
        parser.error("The usage report does not reproduce from the matching scored traces and judge attempts")
    verdicts = evaluate_run(dataset, registry, registry, rows, traces)
    hard = [v.case_id for v in verdicts if v.status == "FAIL"]
    if hard:
        parser.error("Fresh deterministic revalidation failed for " + ", ".join(hard))
    check_credentials([args.output_csv, *args.evaluation_dir.iterdir()])
    print(f"Verified {len(rows)} released case IDs, CSV rows, genuine traces and report entries. "
          "Deterministic replay and credential checks passed.")


if __name__ == "__main__":
    main()
