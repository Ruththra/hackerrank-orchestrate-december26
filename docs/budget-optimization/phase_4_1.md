# Phase 4.1 · Budget optimization engine

**Component acceptance passed.** The host can optimize a typed Stage 2 packet and validate the result without provider calls. The original lettered Stage 4 master text was absent from the available checkout and conversation. The matrix tracks the supplied Phase 4.1 requirements. Exact letter-by-letter reconciliation remains open.

The [Phase 4.2 acceptance record](acceptance.md) contains the subsequent integration and release-wide verification results.

## Host contract

```python
from agent.optimizer import BudgetOptimizer
from agent.optimization_verify import verify_optimization
from agent.services import OptimizationInput

# case_tools is an EvidenceTools binding with an independently authorized date.
inputs = OptimizationInput(
    case_tools.constraint_packet(),
    comparisons=case_tools.comparison_evidence(),
)
result = BudgetOptimizer().optimize(inputs)
violations = verify_optimization(inputs, result)
```

Use a host-authorized date on or after the cutoff. The Stage 2 reader checks publication against `as_of` and effectivity against the authorized rollout date. A dated term without an authorized horizon remains unresolved. The Stage 2–3 acceptance, APIs, and trace paths are documented in the [Stage 2 handoff](../evidence/stage3_handoff.md) and [Stage 3 acceptance](../agent-runtime/acceptance.md). The [published challenge](../../problem_statement.md), [JSON guide](../../dataset/output_json.md), [release template](../../dataset/output.csv), and [worked plans](../../dataset/sample_output.csv) control the contract. The previously recorded hosted header discrepancy remains open.

`OptimizationResult` carries ordered allocations, the residual from rollout alone, the selected option IDs and quantities, conditional projections, source references, booking assessments, exclusions, constraints and slack, and the proof route. `verified` includes a valid zero-spend plan. `infeasible` represents an exhaustively rejected set of mandatory constraints. `unavailable` covers input defects, withheld proof after the configured search bound, or a failed independent check. Every failed solve preserves the original balance. The existing Stage 5 `ExperimentInput` can carry the verified rollout and its packet with quote ingredients. Quote feasibility stays with the experiment service.

## Mathematical model

For each authorized divisible placement choose an integer cent amount `x_i`. A fixed option has a binary variable `z_j` with exact leg prices and projected counts. Each normalized variable `y_j` is either zero or an integer from its minimum purchase `m_j` through its upper bound `u_j`. A unit buys one cent of divisible inventory or one entire fixed option. Each resource has exact rational coefficients and an upper bound `Σ(a_rj × y_j) ≤ b_r`. Minimum spend and service targets become signed rows. Stable scope and ad IDs identify the final rows. All financial decisions use integer cents and exact rational comparisons.

- **Feasible set.** Use the case/campaign-owned scope and ad, selected dated limits, compatible settled primary and secondary cohorts, and request evidence floors. Sum spend across each scope, ad and shared membership. Use the verified capacity only when its unit agrees with the qualifying outcome. The explicit Boston operations clearance supplies a payable dollar ceiling for its exact scope/ad. It does not supply a unit for the positive capacity count. Closed, unpublished, unresolved, and zero-room placements are covered by exclusions or constraints. A recorded disjoint comparison arm can supply pooled metrics only when it covers the exact owned placement and its entire delivery set.
- **Guardrails.** Compare `100 × N` with `L × D` under the stated inclusive operator. Historical authorization requires an observed report and a positive denominator. Use the signed fixed-denominator worst case when the request and audit authorize it. For signed portfolio options, compute `N` and `D` from the option legs. Apply the portfolio inequality across summed counts and a separate threshold for each funded market when specified. Account for overlap and at-most-once purchase.
- **Objective.** Rank divisible cost-planning alternatives by exact historical outcomes per cent. The default bounded cost rollout maximizes useful eligible spend, then conditional qualifying outcomes for that spend. This policy follows the worked rollout convention. An explicitly authorized minimum-cost policy minimizes `S / Q` on a positive funded domain, with optional spend and service floors. Volume maximizes `Q`. Net value maximizes `Σ[Q_i × (v_i − c_i) − S_i]` and books only positive-value candidates. On net-value rollouts the reservation sequence uses the same amounts per media dollar that justify marginal ranking. The full-budget and whole-count contracts apply their specified floors. Dated one-block economics use a conditional unrounded yield with the correct credit basis. Exact objective ties use the documented spend preference and then stable choice keys.
- **Projection.** Signed option counts take precedence. Divisible forecasts transfer the exact scoped historic yield and, when the cohorts match, project the reviewed numerator and denominator independently. The method assumes unchanged eligible delivery and yield. Historical counts remain distinct. A fixed booking with a settled historical guardrail supplies no projected secondary counts merely because it has a primary forecast. The engine reproduces signed exact points and audit bounds. Unsupported statistical intervals are surfaced as unverified.
- **Algorithm.** Enumerate small binary choice sets. For divisible budgets and a nested/disjoint family of uniform spend resources, ranked filling is exact by the single-cent exchange property. For crossing or signed constraints, solve a laminar relaxation for an upper bound and branch on integer domains until all remaining nodes are certified or the limit is hit. The minimum-ratio path iteratively solves the exact additive objective `r × Q − S` and stops at zero improvement. It preserves mandatory service and spending constraints. The engine uses Python's standard library.
- **Verification.** Rebuild feasibility from compiled evidence and choice quantities, independently recompute the published allocations, objective, projections and slacks, and require exact reconciliation. An independently traversed integer grid verifies small problems. The laminar case has an independent single-cent add/remove/swap check. A large coupled search uses the solver's exact relaxation bounds for its optimality proof and the verifier for independent feasibility. The verifier reports independent feasibility only where it lacks an independent optimality certificate. Test instances compare the coupled solver with an independent oracle.
- **Counterfactuals.** `optimization_sensitivity.py` covers fixed-denominator event changes, integer boundaries, one or more qualifying reversals, contribution break-even, and exact economic ties. `BudgetOptimizer.counterfactual` recomputes budget, cap, capacity and unit-value hypotheses with the existing authorization gates. It compares amounts and booking sequence against the base. A scenario cannot reopen an uncertified or ineligible placement. The adjusted result carries a hypothetical marker and must stay outside base approval.

## Reference contribution ledger

The connector fetched both source and license at all four pinned revisions. External code and packages were excluded from this implementation.

| Reference | Verified source and license | Phase 4.1 use and coverage |
| --- | --- | --- |
| digital-budget-optimisation-engine | [Module 5](https://github.com/Hoda834/digital-budget-optimisation-engine/blob/9963f26e4f7e1d675103680666c887c49d43691a/src/claro_engine/modules/module5.py), [MIT](https://github.com/Hoda834/digital-budget-optimisation-engine/blob/9963f26e4f7e1d675103680666c887c49d43691a/LICENSE.txt) | `Module5LPInput` and binding-constraint result motivated explicit model/constraint/result boundaries. Local implementation uses integer cents and signed choices. Scope, capacity and shared-cap tests cover those interfaces. |
| paid-media-agent | [Reads](https://github.com/langchain-ai/paid-media-agent/blob/7cc391c452657e438d3d5f37f52845eefec120c0/src/paid_media_agent/tools/reads.py), [Apache-2.0](https://github.com/langchain-ai/paid-media-agent/blob/7cc391c452657e438d3d5f37f52845eefec120c0/LICENSE) | `ReadDispatcher` informs the existing host-owned scope boundary. Reused local scoped evidence interfaces. Tests reject foreign input and disallowed cohorts. |
| Meridian | [Optimizer](https://github.com/google/meridian/blob/752b6dfbb5bf2468134b895bf940aa9f1a41e578/meridian/analysis/optimizer.py), [Apache-2.0](https://github.com/google/meridian/blob/752b6dfbb5bf2468134b895bf940aa9f1a41e578/LICENSE) | Reviewed `FixedBudgetScenario`, `FlexibleBudgetScenario` and `OptimizationGrid`. Kept explicit scenario assumptions. Fitted response-grid machinery needs evidence and a fitted model unavailable in this release. The scenario tests check isolation and reruns of the local model. |
| AgentEvals | [Strict trajectory scorer](https://github.com/langchain-ai/agentevals/blob/946ad15b9f2ce9bc9843edd2bb773bd07d78ca7e/python/agentevals/trajectory/strict.py), [MIT](https://github.com/langchain-ai/agentevals/blob/946ad15b9f2ce9bc9843edd2bb773bd07d78ca7e/python/LICENSE) | The pinned scorer motivated order-sensitive checks. Used local result digests and tested the two explicitly sequenced worked allocations. Stage 3 retains its existing native tool traces. |

## Requirement coverage

| Supplied requirement | Implementation or evidence | Executed checks |
| --- | --- | --- |
| Stage 1–3, official requirements, worked examples, sources | Existing acceptance and contracts above, dataset knowledge rebuild, pinned contribution ledger | Baseline regression, rebuild, independent input hashes, read-through of worked plans |
| Formal objectives and solver selection | `optimization_model.compile_problem`, `optimization_search.solve`, mathematical model above | Minimum-ratio domain, signed net/count, overlapping options, seeded crossing-cap oracle |
| Eligibility, cutoff, evidence status and compatibility | `_gate`, `_history`, `_comparison_cohorts` in `optimization_model.py` | Published-vs-effective mutation, same-scope arm checks, pending scenarios, minimum-outcome contrast |
| Scope, advertisement, shared and fulfillment limits and local/portfolio guardrails | Resource rows and exact gates in `optimization_model.py` | Cap and capacity units, local-vs-pooled signed cases, overlap, audit bounds, inclusive threshold matrix |
| Deterministic funded amounts, partial or zero funding, request-specific behavior | `BudgetOptimizer.optimize`, `RolloutPolicy`, dated/fixed options, stable ordering | Seventeen worked witnesses including explicit sequences, two priced-test residuals, verified zero and impossible mandatory minimum |
| Sensitivity, counterfactual and forecasting | `optimization_sensitivity.py`, `BudgetOptimizer.counterfactual`, signed/conditional projection methods | Fixed-denominator thresholds, reversal and break-even, signed bounds, negative-to-positive value scenario, unsupported bounds |
| Exact reconciliation, diagnostics and provenance | Integer cents and `Fraction`, `OptimizationResult`, source refs, booking ledger and slacks | Adversarial cent, ID, duplicate, proof-limit and projection tests, repeated digests, independent reconstruction |
| Independent feasibility and optimality | `optimization_verify.verify_optimization` and independent SQL and test oracle | Raw read-only checks for revised booking, 60 exact crossing-cap grids, binary enumeration, exchange checks |
| Genuine LLM separation, documentation and transcript | Unchanged Stage 3 normal execution path, host contract above, append-only `log.txt` | Stage 3 offline regressions, byte-for-byte release rebuild, Phase 4.1 calls made offline |
| Phase 4.2 acceptance | Integration with live reasoning and Stage 5, all 37 worked plans, all 500 scored cases, evaluator and usage artifacts | Pending Phase 4.2 |

## Acceptance evidence and pending work

- Baseline passed 129 tests in 55.135 s. The final regression passed 143 tests in 48.886 s. The 14 optimizer tests passed independently in 0.933 s. The analytical rebuild reproduced the checked outputs and verified all 131 input hashes. The independent SHA-256 comparison also matched all 131 inputs. Existing SQLite helper warnings appeared in the full regression and assertions passed.
- The offline benchmark repeated 34 preloaded packets ten times. All 340 results were verified and each repeat matched the first result's digest. Median solve-and-verify time was 2.809 ms, p95 was 7.647 ms, and max was 11.535 ms. The loop including digest calculation took 1.784 s. Packet retrieval and provider time are outside these measurements.
- The component checks independently reconstructed the revised 108-count Samsung booking into 11 whole outcomes for $150. The fixed reservation cases reproduced $46.65 for the winning CHAGEE alternative and held the whole $135 when both alternatives had negative net value. The two signed portfolio cases selected 20 outcomes from the standalone combination and 17 from the bundle, respectively.
- No provider calls were needed. Live Stage 3 orchestration, host interpretation of unstructured approvals, visual and experiment decisions, and conditional CSV wording are Phase 4.2 integration work. The engine accepts scoped host policy without changing the published CSV shape.
- Generic response curves and statistical uncertainty lack a verified release basis. Unsupported cap units, conflicted comparison eligibility, and free-form economic or approval terms outside verified grammars require additional sourced host interpretation. The component tests do not establish semantic correctness across the full release. The final scored CSV, evaluator artifacts and native coding-session export remain pending.
