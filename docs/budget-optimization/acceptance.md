# Stage 4 · Integration and acceptance

**PARTIAL overall.** The implemented rollout path passed deterministic, financial and representative live integration checks. The original lettered master instructions remain unavailable for A–U reconciliation. The full release has independent rollout feasibility coverage. End-to-end semantic coverage is limited to the worked allocation behavior, targeted scored witnesses, and the live cases below. Some supplied creative promises still require a verified creative observation before spend can be authorized.

## Integration

The development CLI enables the optimizer by default. The Stage 3 agent uses its genuine native interpretation tool, then the host binds the authorized rollout date and compiles the cutoff-visible packet. The host independently verifies the result and sends a compact, read-only decision preview. Model-selected comparison, metric and guardrail reads continue through the existing registry. The final allocations, residual, and projected rows derive from the verified plan. Draft fields supply no allocation override. Rejected results retain a digest and explicit diagnostics with full budget held. Use `--stage3-only` for the legacy reasoning-only path.

The host recognizes the signed tomorrow-rollout language and explicit ISO rollout starts. The cutoff day is the default for a current recommendation. It preserves report publication and limit effectivity as separate checks. Budget-only spending authority is limited to explicitly requested amounts matching the entire remaining budget in a single eligible scope, with no conflicting ad limit. Exact catalog text approvals, signed stills and the signed storefront crop can clear a subset of creative gates. The current evidence reader verifies the asset bytes, exact variant and eligible scope. Unknown capacity units remain unpriced.

The corrected host sensitivity identifies the highest confirmed volume before the secondary filter and checks the fixed review denominator. The host also explains the failing local Seattle standalone guardrail separately from the bundle's portfolio check. The live investigation found an earlier model draft had selected the wrong Chicago witness, which the integrated host calculation now replaces. Compact baseline pages and host-only rendering of booking facts corrected live context overruns and invented numeric fact paths.

## Coverage matrix

The [Phase 4.1 mathematical and requirement matrix](phase_4_1.md) remains the component specification. The entries below map all additional supplied Phase 4.2 requirements. Exact letter-by-letter A–U tracking is unavailable.

| Requirement | Implementation | Acceptance evidence |
| --- | --- | --- |
| Reuse Stage 1–3 and the published contract | Read-only evidence inventory, release registry, Stage 3 provider loop and immutable tools | Analytical byte-for-byte rebuild, 131 release hashes, existing regressions, live replay and official template |
| Integrate and protect deterministic decisions | `CaseAgent`, `execute_rollout`, `verify_optimization`, and output synthesis | Host authority and mutation tests, trace digests, funded decision fields, unavailable and zero-spend handling |
| Interpret dates, approvals and economic policy | `rollout_date`, case-scoped host approval, existing signed term parser, exact objectives and resource rows | Tomorrow portfolio, budget-only case, exact text, signed crop and hash tests, signed finance, time/revision tests |
| Verify worked and scored requests | `code/evaluation/stage4_acceptance.py` using the live host callable and separate read-only SQLite queries | 37/37 allocation matches, all 500 scored cases, repeated status/amount digests and raw cap/ownership checks |
| Mathematical correctness and proof level | Exact cents and fractions, independently evaluated small and laminar cases, exact solver bounds on other feasible cases | Portfolio/whole booking, exact guardrail, raw revised result, crossing-cap oracle, proof-limit and precision tests |
| Native evidence usage and explanations | Stage 4 prompt, native provider tools, separate optimizer event, checked CSV materialization | Fireworks cases and independent replay below |
| Stage 5 readiness | `RolloutExecution.experiment_input()` and typed provenance | [Stage 5 handoff](stage5_handoff.md), residual and quote propagation test |
| Performance, dataset integrity, and transcripts | Acceptance harness, release hashes, native runtime JSONL, append-only development log | Benchmarks and local artifacts below. Active native coding-session export follows the session close. |
| Reference contribution tracking | Independently implemented local optimizer and host integration | [Pinned source and license ledger](phase_4_1.md#reference-contribution-ledger). Phase 4.2 added no external code, packages or licensing obligations. |

## Offline verification

- The final regression passed **151 tests in 46.356 s**, including eight Stage 4 integration tests. The analytical rebuild reproduced its checked outputs byte-for-byte. All 131 original release hashes matched the independent before/after manifest.
- Worked allocation behavior matched **37/37**. The **500/500** scored sweep ran and reconciled. Solver status was **500 verified, 0 infeasible, 0 unavailable**. Among verified results, **452** funded a placement and **48** safely held all funds. **46** of the holds had unresolved creative or placement evidence, including 28 served creative gates and 18 other placement approvals. The other two holds came from the available metrics or economics. These evidence categories describe the verified result's limitations. They are not mutually exclusive with solver verification.
- Scored mathematical checks recorded **75** independently exhaustive and **389** independently exchange-verified optima. The other **36** had independent feasibility and solver-certified optimality. The 537-case repeatability sweep recorded **0** mismatched decisions, **0** constraint or provenance violations, and **0** reconciliation errors.

| Offline phase | Median | p95 |
| --- | ---: | ---: |
| Source packet and authorization | 6.347 ms | 13.177 ms |
| Normalized candidate construction, measured separately | 0.458 ms | 0.988 ms |
| Optimizer API including its own checks | 1.713 ms | 3.955 ms |
| Independent verifier at the integration boundary | 0.737 ms | 1.616 ms |

The full offline run took 16.020 s including repeats, an extra candidate model timing pass, trace encoding and raw checks.

The independent auditor checked scoped ownership, exact cents, scope and dated ad limits, report cutoff and provenance, and budget reconciliation. Phase 4.1 verifier checks on the same results covered broader shared, capacity and portfolio constraints. The batch repeats each rollout and compares its digest. Both the source query and attached databases use SQLite URI `mode=ro`. The 37-worked comparison covers scope, ad, spend, residual and explicitly requested booking order.

```sh
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 code/evaluation/stage4_acceptance.py \
  --dataset-root "$PWD/dataset" --trace-jsonl /tmp/orchestrate-stage4-repeat.jsonl
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild
git diff --check
```

## Live verification

Fireworks returned actual response IDs and usage for the selected `accounts/fireworks/models/deepseek-v4p1-flash-1017` runs.

| Case | Verified output and dynamic evidence | Requests | Elapsed |
| --- | --- | ---: | ---: |
| `case_01` | Native `get_comparisons` returned `ab-test_01`. The materialized text and video placements funded $55 and $110 with $15 held. Both comparison arms were emitted. | 3 | 5.385 s |
| `case_03` | Native guardrail read succeeded. The host selected the Chicago volume leader's 4 late orders in 23 reviews and allowed at most 1. It committed $73 on the guardrail-passing alternative and held $112. | 4 | 7.195 s |
| `case_442` | Native metric retrieval succeeded. The 15% Seattle standalone rate failed the 12% local ceiling. The bundle funded $42 and $58, projected 17 outcomes and 2/30 reviewed events, and held $20. | 4 | 10.952 s |
| `case_59` | Native request interpretation and host prefetch identified both signed economic options. The $135 winner yielded $46.65 versus $26.00. | 2 | 3.475 s |

The selected runs used 257,685 input tokens, 4,347 output tokens and USD 0.053362392 estimated at the provider's configured rates. Across all exploratory requests with reported usage, estimated spending was USD 0.113787192. Seven attempted runs failed during network access, validation or runtime limits. One earlier structurally passing sensitivity decision used the wrong historical leader. The corrected trace supersedes it for acceptance. Replay reproduced all 52 Stage 2 records and nine optimizer input/result digests across the observed attempts. These are development usage figures.

The selected challenge's current MCP upload guidance points to the published CSV contract. The official repository's live `dataset/output.csv` header (blob `c39cb209655a96b74b248f42c0db296dde4f8f8f`) matches the checked-out template and worked output. The current MCP overview did not repeat the old alternate field names. Hosted behavior for an uploaded result remains untested. [Official template](https://github.com/interviewstreet/hackerrank-orchestrate-december26/blob/main/dataset/output.csv) · [Selected challenge](https://www.hackerrank.com/contests/hackerrank-orchestrate-december26/challenges/are-the-campaigns-working)

Offline per-case diagnostics, the benchmark summary, original Fireworks JSONL and replay output are under `analysis/outputs/stage4/` in this checkout. The native coding-agent session stays in its original harness storage and can be finalized after this session closes, as required by the [trace guide](../../agent_trace_instructions.md). The complete scored agent run, final evaluator verdicts and submission packaging remain downstream.
