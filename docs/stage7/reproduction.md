# Stage 7 reproduction

Use Python 3.11 or newer and FFmpeg on PATH. Keep the supplied kickoff files under `dataset/`. Configure `ORCHESTRATE_PROVIDER=fireworks`, `FIREWORKS_API_KEY`, and `GEMINI_API_KEY` through the environment or a local ignored `.env`. The configured Fireworks model is DeepSeek V4.1 Flash 1017. Gemini 3 Flash Preview inspects images and bounded served video. Obtain permission for the stated destinations, artifacts, and total spend before executing.

Use the confirmed deadline expressed with a timezone and the authorized cumulative dollar cap. Resume with the same run directory and model settings. The checkpoint verifies its release and saves native traces, selected rows, and attempt-level reservations. A successfully audited case is reused. After addressing a material failure, use `--retry-failed` to give only failed cases a bounded additional attempt. Pilot checkpoints permit one additional iteration after a demonstrated critical pilot fix.

```sh
python3 code/scored.py --dataset-root dataset --run-dir /tmp/scored-run \
  --deadline 2026-12-13T18:00:00+05:30 --max-cost-usd 20 \
  --authorize-fireworks-and-gemini --workers 3 --pilot

python3 code/scored.py --dataset-root dataset --run-dir /tmp/scored-run \
  --deadline 2026-12-13T18:00:00+05:30 --max-cost-usd 20 \
  --authorize-fireworks-and-gemini --workers 8 --all-scored --semantic-review
```

The second command generates `output.csv`, `evaluation/evaluation.md`, `evaluation/usage_report.md`, and `evaluation/scored_traces.jsonl` when all 500 rows have genuine reasoning and no hard failures. REVIEW findings may produce a nonzero exit status with complete files present. Reported usage comes from the same scored checkpoints and distinguishes unreported attempts and superseded runs. Model reasoning and tool choices can vary across fresh runs. Host data joins, optimizer decisions and financial constraints are deterministic.

For an offline recheck of saved checkpoints, run the scored command with `--all-scored --audit-only` and omit provider options, retry and semantic flags. For an already generated output, use the independent cross-artifact verifier.

```sh
python3 code/verify_scored.py --dataset-root dataset
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=code python3 -m unittest discover -s tests -q
```

The hosted challenge lists the three submission slots and their deadlines. Finish coding-agent session exports before packaging the transcript. [Official submission guide](../../SUBMISSION.md) · [Native trace instructions](../../agent_trace_instructions.md)
