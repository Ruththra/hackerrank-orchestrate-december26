# Stage 7 handoff

Stage 6 is **PARTIAL**. The independent evaluator, correction path and report generators are available. The final 500 scored decisions require authentic model traces and reporting from the same run. Scope the first live verification to approved providers and released image/video cases after receiving explicit authorization. Include priced-trial and signed rollout witnesses and resolve material REVIEW findings before a production batch. The final hosted CSV checker and original Stage 6 A–U requirements are open gates.

## Interfaces

- The standalone evaluator consumes an official-format plan CSV, native JSONL and the certified release. With scored mode and no case filter, it requires 500 released IDs and emits a verdict even for a missing row.
- `code/main.py --evaluation-dir <new-directory>` checks a scoped run before publishing its CSV. A hard failure prevents CSV creation. Unresolved review emits evidence and returns a nonzero exit status.
- `--correction-trace-jsonl <new-file>` authorizes one evaluator-triggered retry per failed case. The original or rejected replacement is kept in a separate trace. Mechanical residual correction is confined to an explicitly requested trace-less repair.
- The optional judge requires `--authorize-semantic-provider` and a positive `--semantic-max-calls`. It receives bounded claim-specific context, runs after the deterministic checks, and can flag semantic contradictions or uncertainty.
- Stage 6 has no bulk paid runner command. Continue to use the official generator and packaging instructions when implementing Stage 7.

## Reproduce offline

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=code python3 -m evaluation.stage6_acceptance \
  --dataset-root dataset --report-dir /tmp/orchestrate-stage6-fixtures

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=code python3 -m evaluation.main \
  --dataset-root dataset --mode scored --output-csv /tmp/orchestrate-stage6-fixtures/scored-plans.csv \
  --offline-fixtures --evaluation-dir /tmp/orchestrate-stage6-eval

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=code python3 -m unittest discover -s tests -q
```

Offline fixtures intentionally return REVIEW where model, creative, causal, or optimization-trace evidence is absent. For a production evaluation, pass the actual scored output and matching trace via `--output-csv` and `--trace-jsonl`. Copy the resulting `evaluation.md` and `usage_report.md` into the submission's evaluation directory only after checking the cohort and coverage. Export this coding session when it closes. [Official output contract](../../problem_statement.md#required-output) · [Submission instructions](../../SUBMISSION.md) · [Trace export guide](../../agent_trace_instructions.md)

## Evidence to carry forward

Stage 5's previously verified authorization decisions continue to control spending. Seven feasible separate-market trial designs now use the unique funded control in the requested market. The Cadbury trial's signed readout is December 14, after its December 13 review. The late readout and any unfunded trial leave the rollout balance unchanged. Trace revalidation now handles runs whose later cases have global call ID offsets, while rejecting gaps.

See the [Stage 6 acceptance report](acceptance.md), [coverage matrix](coverage_matrix.md), [Stage 5 acceptance](../creative-and-experiments/acceptance.md) and [Stage 4 acceptance](../budget-optimization/acceptance.md).
