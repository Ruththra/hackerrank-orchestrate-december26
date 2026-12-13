# Stage 5 Requirements Specification

Persistent local specification for Stage 5 (Multimodal Creative, Video, and Experimental Analysis Engine) and Stage 4 handoff constraints.

## Mandatory Stage 4 Handoff Baseline & Constraints

- Stage 4 baseline: 151 passing automated tests, 37/37 worked allocation matches, 500/500 mathematically verified rollout results (452 funded, 48 zero-spend: 28 unresolved served creative gates, 18 other unresolved placement approvals, 2 metric/economic holds).
- Prioritize the 46 unresolved creative and placement authorization cases; resolve only when verified evidence supports authorization. Never force spending or assume every hold is incorrect.
- Preserve exact Stage 4 interfaces:
  - `agent.optimizer.BudgetOptimizer` (and `BudgetOptimizer.counterfactual`)
  - `agent.rollout.execute_rollout`
  - `agent.rollout.rollout_date`
  - `RolloutExecution.experiment_input()`
  - `agent.services.ExperimentInput`
  - `agent.services.CompletedExperimentInput`
  - `agent.services.CreativeService`, `InspectionInput`, `Observation`, `InspectionResult`, `CreativeComparisonInput`, `CreativeComparisonResult`
  - `agent.services.ExperimentService`, `ExperimentFinding`, `ExperimentPlan`
- Preserve original rollout budget, exact reconciliation, guardrails, scope restrictions, and independent financial validation.
- Keep hypothetical allocations and future experiment costs strictly outside the current rollout ledger.
- Prioritize substantial context reduction from Stage 4's ~64,421 input tokens per selected live case without removing decision-critical evidence or genuine LLM reasoning.

## Phase 5.1 — Complete Multimodal and Experimental Analysis Engine (Sections A–O, R–S)

| ID | Requirement | Key Criteria |
| --- | --- | --- |
| A | Stage 1–4 implementation, interface and acceptance audit | Inspect existing modules, Stage 4 handoff/acceptance, and preserve all verified contracts. |
| B | Official requirement and worked-example analysis | Ground in `problem_statement.md`, `dataset/output_json.md`, `analysis/reports/10_dataset_knowledge.md`; never use worked answers as runtime evidence. |
| C | External reference repository inspection and license verification | Verify Pixel, Paid Media Agent, AgentEvals, CLARO availability, source, licenses, and compatibility. |
| D | Secure local media retrieval and exact asset identification | Read-only `dataset/` access, path-traversal/symlink rejection, SHA-256 digest verification, exact `ad_id`/`delivery_id`/`scope_id`/asset binding. |
| E | Advertisement copy analysis | Deterministic extraction and structured analysis of `copy`, `headline`, `cta`, claims, and policy/gate terms; separate observed text from interpretation. |
| F | Genuine vision-based image analysis | Genuine multimodal vision inspection returning `Observation`s with `normalized_box`, asset provenance, and `SourceRef`; no hallucinated details. |
| G | Genuine video analysis with original timestamps | Genuine multimodal video inspection preserving `original_timestamp_ms` / `OriginalWindow(start_ms, end_ms)` aligned to served original file. |
| H | Deterministic video segment metric calculations | Exact `Decimal`/integer calculations on `video_segment_metrics.sqlite`; pool numerators/denominators before rates; enforce `as_of`; separate `0` vs `pending` vs `unavailable`. |
| I | Decision-aware multimodal tool selection | Selective invocation of text, metadata, image, or video inspection only when decision-relevant. |
| J | Creative variant and authorized peer comparisons | `CreativeService.compare` for owned variants and authorized peer benchmarks (`peer_benchmark=True`) with scope/date/cutoff checks. |
| K | Completed A/B comparison analysis | `ExperimentService.analyze` evaluating `as_of`-visible comparisons, arm membership, pooled metrics, and secondary limits with `SourceRef`. |
| L | Statistical and causal limitations | Explicit identification of observational vs. randomized design, confounding, small/imbalanced denominators, pending windows, and scope mismatches. |
| M | Controlled future experiment design | `ExperimentService.propose` designing arms, isolated varied factor, held-fixed factors, and explicit `decision_rule` tied to primary metric and secondary limit. |
| N | Exact experiment cost, budget and deadline feasibility | Deterministic `Decimal` cost for both arms + fees vs. `available_for_test_usd` residual (`fits_budget`), and enrollment/delivery/reporting window vs. deadline (`fits_deadline`). |
| O | Evidence-grounded creative recommendations & actionable briefs | Grounded in observed copy/visual/video/comparison evidence; clearly separate observed evidence, causal findings, and hypothetical briefs. |
| R | Safe caching, selective media inspection, token optimization, security & error recovery | Cache intrinsic asset observations by SHA-256/window/mode/model/prompt without cross-case leakage; prompt-injection resistant framing; bounded retries/fallback to `unavailable`. |
| S | Evidence provenance, component tests & representative live multimodal verification | Full `SourceRef` provenance, deterministic unit/component suite, and genuine live multimodal verification (image + video + gate/experiment). |

## Phase 5.2 — Integration, Verification and Final Acceptance (Sections P–Q, T–U)

- **P**: Official structured JSON output integration (`output.csv` columns, `creative_recommendations_json`, `comparisons_json`, `evidence_refs_json`).
- **Q**: Integration with Stage 3 agent, dynamic tool registry, Stage 4 deterministic optimizer, creative eligibility re-evaluation, and optimizer revalidation.
- **T**: Authentic execution traces, evidence provenance, comprehensive automated/adversarial testing, 37 worked examples validation, 500 scored routing/capability coverage, representative live end-to-end multimodal execution, and defect/regression resolution.
- **U**: Actual token usage, model calls, cache hits, latency and cost measurements, final requirement coverage audit, competition-required `log.txt`, Stage 5 acceptance report, and Stage 6 handoff.
