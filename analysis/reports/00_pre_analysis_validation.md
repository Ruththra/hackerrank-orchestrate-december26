# Phase 00 · Pre-analysis validation

**Overall readiness: PASS for read-only dataset analysis.** The kickoff inputs, local tools, and repository layout are ready. A live-guide header discrepancy is open for submission verification. The runnable solution, scored evaluation, and upload artifacts are future deliverables.

Validated December 12, 2026 (Asia/Colombo), on `main` at `25051b7`. PASS means the check succeeded, FAIL means a checked requirement or comparison failed, and UNKNOWN means the available evidence did not resolve the question.

## Validation results

| Item | Status | Verified finding |
| --- | --- | --- |
| 1. Instructions, rules, scoring, and submission requirements | **PASS** | Reviewed the local challenge contract and submission guides, the official participant guide, and the selected challenge's live Orchestrate requirements. The CSV source discrepancy is recorded below. |
| 2. Repository structure and `AGENTS.md` | **PASS** | The analysis scripts, reports, generated outputs, agent modules, prompts, SQL, tests, evaluator, and documentation paths exist. `AGENTS.md` covers input integrity, evidence cutoffs, deterministic calculations, evaluation, efficiency, and transcript logging. `code/main.py` and `code/evaluation/main.py` are empty supplied starters. |
| 3. Python, SQLite, and required dependencies | **PASS** | Python 3.14.4 and its standard-library SQLite 3.46.1 work. Read-only `ATTACH` passed. `ffmpeg`, `ffprobe`, `zip`, and `unzip` are available. The standalone `sqlite3` executable is absent. Python provides the required SQLite access. The checkout declares no third-party dependencies, and none were installed. |
| 4. Dataset access and readability | **PASS** | All 131 supplied files were read in full. All eight SQLite databases opened with `mode=ro` and passed `PRAGMA quick_check`. All 31 Markdown files decoded as UTF-8 and `ffprobe` recognized a stream in each of the 88 media files. The four CSVs parsed successfully. |
| 5. Original competition file integrity | **PASS** | Git comparison against starter commit `44cc3a7` found no changes to `dataset/`, the competition guides, or the starter entry points and evaluator files. SHA-256 matched the earlier pre-foundation snapshot for all 139 other original tracked files. `AGENTS.md` carries the authorized foundation extension. Phase 00 changed only the new report and append-only log. |
| 6. Git state and baseline checkpoint | **PASS** | Before writing this report, `main` was clean at `25051b7` with only ignored `log.txt`. Ignore rules cover generated analytical outputs, traces, staging, and the three submission files. Use `25051b7` as the development baseline and commit this report separately. |
| 7. Missing information, restrictions, and blockers | **UNKNOWN** | Exact challenge-level scoring weights and hosted CSV validator behavior remain unverified. The future model stack and resource requirements are undecided. These open points do not block analysis. |
| 8. Published criteria for subsequent analysis | **PASS** | Identified the challenge's evidence, reasoning, and decision checks and mapped each to analysis questions below. |

CSV checks confirmed 500 unique scored IDs, 37 unique sample request IDs, and 37 worked outputs with the same IDs as the sample requests. The blank template has the published header and zero data records. The worked outputs use that header and the JSON columns parse as arrays of objects. Media checks covered file structure and stream recognition. Creative interpretation and case-level evidence joins are outside Phase 00.

## Competition rules and submission

- Participants work individually and may choose their AI tools, models, framework, and language. Build a runnable allocation agent and an evaluator that reviews the full scored run. Use supplied records and the request's `as_of` cutoff to support each decision. [HackerRank participant guide](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate) · [Problem statement](../../problem_statement.md)
- Generate root-level `output.csv` through the solution's API. It needs one row per scored `case_id`, the exact header below, UTF-8 with LF, and compact JSON arrays of objects. Empty arrays use `[]`, undefined or pending values use `null`, and observed zeros use `0`. Correct errors in the solution and rerun it. [Submission guide](../../SUBMISSION.md#output-csv) · [JSON field guide](../../dataset/output_json.md)
- Include runnable source, prompts and tools, dependency declarations, reproduction instructions, scored agent traces, `evaluation/evaluation.md` with one verdict per scored case, and the full-run token and cost report at `evaluation/usage_report.md` in `code.zip`. Keep kickoff data, caches, installed packages, and credentials outside the archive. Include `log.txt` and `agent-trace.zip` at the root of `chat_transcript.zip`. [Submission guide](../../SUBMISSION.md) · [Trace instructions](../../agent_trace_instructions.md)
- The selected challenge's live MCP context lists three required slots for `code.zip`, `output.csv`, and `chat_transcript.zip`, each capped at 52,428,800 bytes (50 MiB). Submission closes December 13 at 18:00 Asia/Colombo (12:30 UTC). The required AI interview has a deadline of December 13 at 19:00 Asia/Colombo (13:30 UTC) and becomes available after successful submission. [Selected challenge](https://www.hackerrank.com/contests/hackerrank-orchestrate-december26/challenges/are-the-campaigns-working) · [Official December timeline](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate#timeline-and-rewards-for-the-december-2026-edition)

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

## Published scoring and analysis priorities

The organizer's general guide lists code quality (30%), output quality (30%), the AI interview (30%), and the development transcript (10%). It says the weighting can vary by edition. These figures describe the published general framework. The challenge-specific sources reviewed give qualitative output criteria and evaluator checks. [Official scoring guide](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate#how-scoring-works-in-orchestrate) · [Challenge evaluation](../../README.md#evaluation)

| Published criterion | Implication for dataset analysis |
| --- | --- |
| **Evidence retrieval and cutoff** | Map case, campaign, scope, ad, delivery, and report IDs. Determine where publication dates, measurement windows, and comparison availability constrain what was knowable at `as_of`. Retain source IDs for reproducible citations. |
| **Metric correctness and secondary limit** | Inventory qualifying outcome definitions, units, underlying counts, denominators, and statuses. Identify which records can be pooled and distinguish observed zeros from pending, unavailable, or partial results. |
| **Eligibility, allocation, and budget** | Trace placement eligibility, scope and ad caps, and remaining budget by case. Determine how to verify that rollout allocations and unallocated spend reconcile and support the primary metric and secondary limit. |
| **Creative evidence and comparisons** | Trace decision-relevant copy, images, and timestamps to the corresponding deliveries. Compare completed arms with both metrics and identify which factors were controlled. Check whether peer benchmarks are comparable and whether proposed tests fit the remaining rollout budget and delivery-plus-reporting timeline when specified. |
| **Traceable rationale and output** | Make worked samples useful for testing by tracing each recommendation from evidence through metrics to the final allocation. Validate future output schema and scored-case coverage independently of decision quality. |

The analysis actions above are derived from the [problem statement](../../problem_statement.md#what-you-need-to-build) and [evaluator requirements](../../problem_statement.md#evaluationmd-inside-codezip). Token and cost reporting is a published deliverable. Its effect on the challenge score is unverified.

## Open issues and working assumptions

- **FAIL · CSV header agreement across sources.** The live overview names `allocation_plan_json`, `metrics_json`, `creative_changes_json`, and `comparison_json`. The published statement, README, blank template, and worked output agree on the header above, and the live upload instructions direct participants to the published contract. Use that header for development. The hosted validator's handling remains **UNKNOWN**.
- **UNKNOWN · Detailed challenge rubric.** No challenge-specific numerical subweights, pass thresholds, or hidden check logic were available in the sources reviewed. Use the published qualitative checks for analysis.
- **UNKNOWN · Final runtime requirements.** Model/provider choice, credentials, quota, and any future dependency declarations remain open. Phase 00 established the local prerequisites for analysis.
- **Working assumption · Keep source files read-only at runtime.** The dataset retains its checkout permissions. Continue opening SQLite inputs with `mode=ro` and write generated files under `analysis/outputs/`. Case-level joins, metric semantics, and creative interpretations remain to be established during analysis.
