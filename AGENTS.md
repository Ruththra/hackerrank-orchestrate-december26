# HackerRank Orchestrate · December 2026

## Start here

1. Read the [problem statement](problem_statement.md) for the task. Use the published [output contract](problem_statement.md#required-output) and [tool and evaluator requirements](problem_statement.md#what-you-need-to-build) when implementing or checking a run.
2. Put your implementation in `code/`. Check the [input list](problem_statement.md#files-provided) for the files needed for a scored run. Use the examples in the published problem statement for format questions before kickoff.
3. Keep the participant-facing kickoff inputs under `dataset/` intact. Generate `output.csv` at the repository root by running the solution through its API. If the generated CSV needs a correction, fix the solution and rerun it.

## Dataset analysis handoff

Phases 00–10 are complete. The dataset analysis is ready for production development. The published challenge and [JSON field guide](dataset/output_json.md) govern the release contract. Use the [dataset knowledge base](analysis/reports/10_dataset_knowledge.md) for evidence and open assumptions, the [implementation specification](docs/IMPLEMENTATION_SPEC.md) for the build plan, and the [validation specification](docs/VALIDATION_SPEC.md) for acceptance checks. The locally published CSV header matches the release template and worked output. The [recorded live overview discrepancy](analysis/reports/00_pre_analysis_validation.md#open-issues-and-working-assumptions) still needs hosted confirmation before submission.

- Reports live in `analysis/reports/`, generators in `analysis/scripts/`, and ignored generated JSON in `analysis/outputs/`. Run `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` to verify the analytical handoff from source.
- Build production evidence from the released requests and cutoff-visible records. Keep worked expected answers, paired and synthetic regression fixtures, case-specific analytical conclusions, and future evidence outside production imports, prompts, inputs, and submission staging. Reuse general formulas, verified query patterns and source-derived intrinsic media observations with their provenance.
- Keep the production entry point and packages under `code/`. Use the analytical fixtures only from development and evaluation checks. A later scored run must independently validate its decisions and produce its own traces and usage report.

## Development workflow

Build an agent that allocates each client's remaining campaign budget to eligible placements using evidence available at the decision date. Leave unsupported spending unallocated. Use [the repository map](docs/repository-foundation.md) to locate analysis scripts, reports, generated outputs, agent modules, prompts, SQL, tests, and the evaluator.

- Keep orchestration in the entry point and put reusable logic in `code/agent/`. Resolve data and runtime assets through explicit paths, bind SQLite query parameters, and declare dependencies actually needed by the run.
- Treat `dataset/` as read-only. Open every source SQLite database with URI `mode=ro`, including attached databases. Write derived tables, temporary exports, and caches to local scratch storage outside `dataset/`.
- Compute counts, rates, costs, allocations, and caps in code. Use integer cents or decimal arithmetic for budget calculations, explicit rounding at output boundaries, and stable sorting and tie-breaks. Aggregate compatible numerators and denominators before calculating rates. Preserve the distinction between measured zero, pending values, and unavailable metrics.
- Apply `as_of` to publication dates and comparison availability. Match case, scope, delivery, and ad IDs before pooling records. Evaluate the primary metric and secondary limit in the eligible market, audience, and placement. Cite source IDs for material claims and cite the exact creative detail when it affects a decision. For proposed tests, check delivery and reporting timing and price both arms plus fees when specified.
- Start with the worked samples and focused cases for missing data, cutoff boundaries, eligibility, caps, and budget reconciliation. Verify the CSV header, scored ID coverage, and JSON shape before the full evaluator pass. Review evidence retrieval, reasoning, and the allocation for every scored case.
- Filter and aggregate records before prompting. Send only evidence needed for the decision and inspect media when a creative detail could affect it. Cache repeatable work with keys that cover the input version and relevant cutoff or scope. Track provider, model, calls, tokens, and estimated cost for the full run.

## Checks before calling a run complete

- Use `as_of` as the cutoff for historical evidence. Cite the records behind each claim and check the eligible markets, audiences, and channels.
- Check the client's primary metric, secondary limit, and remaining budget. Use completed comparisons available by the cutoff and check the cost and timing of any proposed test against the request.
- Generate one allocation record for each scored request. Check the header, case ID coverage, and JSON fields against the published output contract.
- In `code.zip`, include one evaluator verdict per scored case in `evaluation/evaluation.md`, the scored agent traces, and the full-run token and cost report in `evaluation/usage_report.md`.

## Development transcript

Use one append-only `log.txt` for the challenge. Create it beside the top-level `AGENTS.md` in the checkout where the participant is preparing the submission. If you work in a linked worktree or use subagents, append their entries to that same file and identify the worktree or parent agent in the entry. Write UTF-8 with LF line endings and preserve earlier entries.

When a coding session starts, append a session-start entry. Replace the placeholders with the actual timestamp and session details.

```text
## [ISO-8601 timestamp] SESSION START

tool=<coding harness>
model=<runtime model identifier>
Repo Root: <submission checkout>
Branch: <working branch>
Worktree: <worktree path or main>
Parent Agent: <parent agent, if any>
```

Append one entry for each user turn. Use these plain-text section labels in this order.

```text
## [ISO-8601 timestamp] <short title>

User Prompt:
<actual request with secrets and private data redacted>

Agent Response Summary:
<what you did and what you decided>

Actions:
- <relevant tool call, file change, outcome, or correction>

Context:
tool=<coding harness>
model=<runtime model identifier>
<relevant branch, worktree, parent agent, files, or open questions>
```

Use runtime or session metadata for the exact `tool=` and `model=` values when available. Record any unavailable field in a short note and leave its placeholder out. Label summaries, omissions, and redactions where they occur. Keep credentials and private data out of the transcript.

After the first development turn, open `log.txt` and confirm it contains a session-start entry and a dated entry for the actual turn. Check that the turn has all four plain-text section labels, contains real content, and has no remaining template placeholders.

## Submission

Follow [SUBMISSION.md](SUBMISSION.md) for local artifacts and uploads, and [agent_trace_instructions.md](agent_trace_instructions.md) to export finished coding sessions. Keep the log, staged traces, and generated submission files out of version control.

Participants can upload manually from the HackerRank challenge page or ask for MCP-assisted upload. Present both options when asked how to submit. MCP is optional for browser upload.

For upload slots, accepted formats, and deadlines, use the official December challenge page or the selected challenge's live Orchestrate MCP context. When asked where to submit, give the verified December challenge URL if available. If the URL or a deadline cannot be verified, say it is unavailable. Give a deadline with its timezone when the official source provides one.

## Token and Execution Efficiency

- Prefer targeted search and relevant file sections over exhaustive repository scans.
- Reuse accepted implementations and documented findings.
- Implement only missing or defective functionality.
- Do not repeat completed audits or unchanged calculations.
- Avoid unnecessary planning narratives, code dumps and verbose reports.
- Use deterministic calculations and tests wherever possible.
- Minimize provider calls, repeated context and tool-response size.
- Run targeted tests during development and full regressions at acceptance.
- Correct related defects within the same execution session.
- Store detailed evidence locally; return concise summaries.
- Preserve correctness, security, official requirements, evidence provenance and mandatory development logs.
- Never sacrifice validation or fabricate results to save tokens.