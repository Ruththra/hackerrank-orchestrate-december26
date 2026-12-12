# Repository foundation

## Directory map

```text
.
├── analysis/
│   ├── scripts/          Dataset inspection and exploration scripts
│   ├── reports/          Reviewed analysis findings and methodology
│   └── outputs/          Generated tables, plots, and scratch outputs
├── code/
│   ├── main.py           Supplied Python solution entry point
│   ├── agent/            Agent implementation and runtime tools
│   ├── prompts/          Runtime prompt templates
│   ├── sql/              Reusable runtime and evaluator queries
│   └── evaluation/       Local evaluator entry point and required scored reports
├── dataset/
│   ├── campaign_briefs/  Supplied campaign briefs
│   ├── media/            Supplied creative assets
│   └── …                 SQLite databases, CSVs, and JSON field guide
├── tests/                Unit tests, sample checks, and contract validation
└── docs/                 Development notes and repository guidance
```

Keep exploratory SQL with its analysis script unless the solution or evaluator reuses it. Save local evaluator scratch output under `analysis/outputs/`. Stage the required full-run reports from `code/evaluation/` and include the scored agent traces when building the submission.

## Supplied inputs and development state

- The [published problem statement](../problem_statement.md#files-provided) lists eight SQLite databases, 30 campaign briefs, and the scored and sample request CSVs. The checkout also includes 60 JPGs and 28 MP4s.
- `dataset/sample_output.csv` has worked plans. `dataset/output.csv` supplies the header, and [the JSON field guide](../dataset/output_json.md) supplies field examples.
- `code/main.py`, `code/evaluation/main.py`, and the two evaluator report files are empty starters. The checkout has no dependency manifest or test runner configuration. Python is the supplied starting point. The challenge also accepts another language with documented setup and run commands.
- Source files retain their checkout permissions. Future readers must enforce read-only access in code, including SQLite URI `mode=ro`. Analysis and solution development are pending.

## Submission paths

Run the implemented solution through its API to generate root-level `output.csv` with one record per scored case. The Python starter command is `python3 code/main.py`.

Stage the runnable solution and evaluator for root-level `code.zip`, including scored traces, `evaluation/evaluation.md`, and `evaluation/usage_report.md` at those archive paths. Include runtime prompts, queries, dependency declarations, and reproduction instructions as applicable. Keep exploratory artifacts outside the archive.

Build root-level `chat_transcript.zip` with `log.txt` and `agent-trace.zip` at its archive root. Follow the [submission guide](../SUBMISSION.md) and [trace export instructions](../agent_trace_instructions.md) when the scored run and coding sessions are complete.
