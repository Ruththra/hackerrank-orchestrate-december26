# Repository foundation

## Directory map

```text
.
├── analysis/
│   ├── scripts/          Dataset inspection and exploration scripts
│   ├── reports/          Reviewed analysis findings and methodology
│   └── outputs/          Generated tables, plots, and scratch outputs
├── code/
│   ├── main.py           Scoped agent runner
│   ├── scored.py         Checkpointed scored runner
│   ├── agent/            Agent implementation and runtime tools
│   ├── prompts/          Runtime prompt templates
│   ├── sql/              Reusable runtime and evaluator queries
│   └── evaluation/       Independent evaluator and report generators
├── evaluation/           Generated scored reports and traces (local)
├── dataset/
│   ├── campaign_briefs/  Supplied campaign briefs
│   ├── media/            Supplied creative assets
│   └── …                 SQLite databases, CSVs, and JSON field guide
├── tests/                Unit tests, sample checks, and contract validation
└── docs/
    ├── evidence/                     Data access, metrics, and guardrails
    ├── agent-runtime/                Native tools and provider integration
    ├── budget-optimization/          Allocation and mathematical verification
    ├── creative-and-experiments/     Media evidence, clearances, and trials
    ├── evaluation/                   Independent checks and bounded correction
    └── scored-execution/             Production runs, verification, and handoff
```

Keep exploratory SQL with its analysis script unless the solution or evaluator reuses it. Save local evaluator scratch output under `analysis/outputs/`. Stage the generated full-run reports and scored traces from root `evaluation/` when building the submission. Stage numbers identify development milestones in the acceptance records. The documentation folders follow the components they describe.

## Supplied inputs and development state

- The [published problem statement](../problem_statement.md#files-provided) lists eight SQLite databases, 30 campaign briefs, and the scored and sample request CSVs. The checkout also includes 60 JPGs and 28 MP4s.
- `dataset/sample_output.csv` has worked plans. `dataset/output.csv` supplies the header, and [the JSON field guide](../dataset/output_json.md) supplies field examples.
- The scoped runner and independent evaluator are implemented in `code/main.py` and `code/evaluation/main.py`. See the [scored-run instructions](scored-execution/reproduction.md) for dependencies and the production entry point.
- Release readers open each SQLite source in read-only mode. Keep supplied data intact.

## Submission paths

Run the implemented solution through its API to generate root-level `output.csv` with one record per scored case. The [scored runner](scored-execution/reproduction.md) writes that file and the matching reports.

Stage the runnable solution and evaluator for root-level `code.zip`, including scored traces, `evaluation/evaluation.md`, and `evaluation/usage_report.md` at those archive paths. Include runtime prompts, queries, dependency declarations, and reproduction instructions as applicable. Keep exploratory artifacts outside the archive.

Build root-level `chat_transcript.zip` with `log.txt` and `agent-trace.zip` at its archive root. Follow the [submission guide](../SUBMISSION.md) and [trace export instructions](../agent_trace_instructions.md) when the scored run and coding sessions are complete.
