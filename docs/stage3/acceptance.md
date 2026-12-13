# Stage 3 · Agent runtime and acceptance

**Overall status** BLOCKED. Phase A passed. Phase B implementation and local checks passed. Phase C local checks passed. Genuine provider execution and live integration remain blocked by the missing OpenAI API credential.

## Phase A · Architecture decision

Use a synchronous Python loop and one OpenAI adapter. The host binds the immutable Stage 2 request, serves compact evidence, owns arithmetic and output materialization, and records every dispatch and validation outcome. The model interprets the brief, chooses additional evidence, and produces a structured synthesis. Stage 4 and 5 use typed host interfaces.

| Option | Decision |
| --- | --- |
| Native provider and custom loop | Direct control over validation, retries, token limits and per-case traces. Accuracy relies on the same evidence and provider as either framework. A fake transport tests the provider boundary without network dependencies. |
| LangChain | Tool adapters and callbacks could improve portability. This release uses one provider and already has a dedicated registry and traces. Framework schemas and callback configuration add dependencies and another serialization boundary. |
| LangGraph | Explicit nodes, persistence and recovery suit long-lived or branching workflows. Each case here runs one bounded loop with no persisted checkpoint. Typed state and in-order events cover the present replay and testing needs. |

The local published header and JSON guide govern. The live guide confirmed the selected challenge and artifact slots. The hosted header discrepancy remains open for submission. Native coding-session exports belong to the separate transcript workflow. Runtime events and Stage 2 replay records are separate from the coding transcript.

| Reference | Pinned revision or inspected blob | Source and pattern |
| --- | --- | --- |
| [Official HackerRank](https://github.com/interviewstreet/hackerrank-orchestrate-december26) | `44cc3a7d4938176de59dc28420d9ce95839f380a` | Published problem, JSON contract, submission and trace guides. No license in the previously inspected starter tree. |
| [Paid Media Agent](https://github.com/langchain-ai/paid-media-agent/blob/7cc391c452657e438d3d5f37f52845eefec120c0/src/paid_media_agent/tools/reads.py) | `7cc391c452657e438d3d5f37f52845eefec120c0` | Apache-2.0. `ReadDispatcher.resolve` and `scope_arguments` use server-side scope and typed dispatch. Adopted bounded previews and host-owned authority. |
| [AgentEvals](https://github.com/langchain-ai/agentevals/blob/946ad15b9f2ce9bc9843edd2bb773bd07d78ca7e/python/agentevals/trajectory/strict.py) | `946ad15b9f2ce9bc9843edd2bb773bd07d78ca7e` | MIT. `_scorer` normalizes ordered messages and compares decoded calls. Adopted ordered call/result identities and separate replayable result verification. |
| [CLARO](https://github.com/Hoda834/digital-budget-optimisation-engine/blob/9963f26e4f7e1d675103680666c887c49d43691a/src/claro_engine/modules/module5.py) | `9963f26e4f7e1d675103680666c887c49d43691a` | MIT. `Module5LPInput` and `Module5LPResult` motivate separate inputs, binding constraints and diagnostics. Local inputs retain exact published limits and cents. |
| [Pixel](https://github.com/EnesYilmazcode/Pixel/blob/ff68ff10b0bb86b2d2e8e712f2a75ca638174679/backend/schemas.py) | `ff68ff10b0bb86b2d2e8e712f2a75ca638174679` | MIT. `PredictResult` locates image observations and preserves dimensions. Use the existing Stage 2 descriptors and inspection bounds in Stage 5. |
| [LangGraph](https://github.com/langchain-ai/langgraph/blob/288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db/libs/langgraph/langgraph/graph/state.py) | `288f4046d72b2af31b1c5a9b3b8f5ce6a97ed0db` | MIT. `StateGraph.__init__` separates trusted context from state. |

Pinned required reference source sections were fetched through the GitHub connector. Licenses for the four required references and broader source findings are recorded in the [Stage 2 audit](../stage2/repository_audit.md#reference-repositories-at-inspected-revisions). LangGraph's MIT license was inspected in its public tree. Competition permission to vendor third-party code was unverified. All runtime code is local and independently implemented.

The [GPT-5.4 mini model page](https://developers.openai.com/api/docs/models/gpt-5.4-mini) lists tool calling and structured output support and standard rates of USD 0.75 input, 0.075 cached input, and 4.50 output per million tokens. The default is the listed snapshot `gpt-5.4-mini-2026-03-17`. [Chat Completions API](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) documents request fields and usage. Other models can be selected by the host. Unverified rates yield an unknown estimate.

Phase A gate passed. At baseline 96 regression tests ran in 57.419 s. Stage 1 rebuilt byte-for-byte and verified 131 release hashes. The older Stage 2 benchmark was reviewed for page sizing and will not be rerun as an orchestration benchmark.

## Phase B · Implementation

| Path | Interface |
| --- | --- |
| `code/main.py` | Development entry point for selected cases or the 37 samples. A supplied trace path creates a new JSONL file. Standard output is the default. |
| `code/agent/provider.py` | Injectable `Model` protocol, native OpenAI tools and JSON schema, response/request IDs, sanitized errors, transport timeout and bounded retries. The API receives `store=false`. |
| `code/agent/model_tools.py`, `relational.py`, `temporal.py`, `tools.py` | Ten controlled evidence routes, compact projections, exact headroom and count boundaries, observed comparison primitives, and an opt-in one-delivery funnel snapshot view. Reuses Stage 2 revision selection and bound SQL. |
| `code/agent/runtime.py`, `code/prompts/stage3.md` | Immutable trusted context, baseline request/guardrails/constraints, verbatim multi-requirement interpretation, dynamic native calls, case-local deduplication, and bounded field-level repair. |
| `code/agent/synthesis.py` | Typed internal answers, exclusions and published row. The host resolves numeric facts and cited records, reconstructs comparison findings, materializes guardrails, and validates the published result independently of the model. |
| `code/agent/services.py` | Host-owned optimizer, inspection, creative comparison and experiment interfaces. |

The initial four Stage 3 tests passed in 0.873 s. The scripted comparison and sensitivity runs used different model-selected reads. The tool-replay check reproduced the returned evidence on a fresh reader. Baseline evidence reached the scripted model for all 37 samples. Tool projections for two unfiltered sample metric pages exceeded the preview limit. The runtime returns an explicit size error and accepts narrower pages. It can shrink oversized baseline pages before continuing.

### Running and reading the result

Python and its standard library supply the runtime. The API and read-only evidence layer were tested with Python 3.14.4 in this checkout. Provide credentials through `OPENAI_API_KEY`. The supported settings are `ORCHESTRATE_PROVIDER` (OpenAI), `ORCHESTRATE_MODEL` (defaults to the verified snapshot), `ORCHESTRATE_REASONING_EFFORT` (defaults to `low`, empty to omit), `ORCHESTRATE_TIMEOUT_SECONDS` and `ORCHESTRATE_RETRIES`.

```sh
python3 code/main.py --dataset-root "$PWD/dataset" \
  --case-id case_01 --case-id case_03 --case-id case_12 \
  --trace-jsonl /tmp/orchestrate-stage3-smoke.jsonl
```

`--all-samples` runs the 37 sample cases. Python callers can pass a `Limits` object for model calls, provider attempts, tool calls, corrections, output and cumulative tokens, context and preview bytes, and elapsed time. The CLI exposes model calls, total tokens and duration. Input preflight uses serialized bytes plus a framing allowance. Successful responses supply actual usage, which the runtime checks at call boundaries. Transport timeouts bound individual I/O, and the case deadline is checked before and after operations. Failed network attempts can lack provider usage. The report retains reported-attempt counts and unknowns. When cached input is unavailable, the standard-rate estimate prices all reported input at the uncached rate.

Each case records the snapshot model, prompt digest, trusted context, ordered tool and provider events, response IDs, error and retry state, validation, corrections, usage and the final result when validated. Stage 2 call records contain qualified source references and canonical result digests. Replay a complete run by passing their original ordered JSONL records to `verify_replay` in a fresh reader with the same release identity and authorized rollout dates. The CLI fingerprints the selected request CSV, registered briefs and databases. Referenced media content is tracked by the Stage 2 asset hash. Older comparison digests require the Stage 2 revision that originally produced them.

### Stage 4 handoff

Use `OptimizationInput(case_tools.constraint_packet(), forecasts)`. The packet carries the exact request, budget, scoped historical metrics, guardrail status, eligible inventory, local and shared caps, signed booking terms, capacities, portfolio restrictions and test quote ingredients. The calling host authorizes the rollout date. Forecast inputs carry source references, numeric bounds, units and method. The optimizer returns an explicit status, exact funded placements and residual, binding constraints, excluded candidates and diagnostics. Until the optimizer is implemented, Stage 3 returns a held budget and defers optimization-dependent answers.

### Stage 5 handoff

Use `MediaReader.inspection_source` to resolve an `InspectionInput` from an exact served creative, authorized delivery, attachment and optional original-video window. Inspection results carry provenance and original timestamps or image coordinates. The creative comparison input preserves peer context. `CompletedExperimentInput` carries recorded arms and sources. `ExperimentInput` carries a verified rollout, residual and signed quote ingredients. `ExperimentPlan` preserves arm design, switch rule, feasibility and explicit missing values. Stage 3 already reconstructs observed arm results and can cite exact catalog text. Visual observations, future test designs and feasibility remain service-dependent.

## Phase C · Verification

```sh
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild
sha256sum -c --quiet /tmp/orchestrate-stage3-dataset.sha
git diff --check
```

The full suite passed 112 tests in 52.332 s, including 96 Stage 2 regressions and 16 Stage 3 tests. The release-wide Stage 2 trace check covered 5,371 calls and reproduced 2,110 owned deliveries. Separately, all 1,611 baseline preview reads succeeded across 537 cases without a smaller-page retry. The existing Stage 2 suite emitted warnings from independent SQLite test helpers. Its assertions passed. The analytical rebuild and independent before/after SHA-256 checks verified all 131 released inputs.

The 37-case scripted structural smoke produced 37 validated development decisions in 0.807 s wall time. Median and p95 per-case time were 20 and 34 ms. It recorded 74 scripted model calls, 148 tool invocations and 111 Stage 2 reads, with 648 ms in Stage 2 dispatch. Scripted usage and mock HTTP response counts exercise the recorder. Real provider token totals, caching, latency and cost remain unavailable. The live smoke entry point exited with code 2 and `missing_openai_api_key` before any provider request.

Earlier negative checks found two fixture errors. The pending sample held a secondary result, and a scripted summary used a number word its own test should avoid. The corrected fixtures point to the actual pending report and use descriptive prose.

| Acceptance criterion | Status | Evidence |
| --- | --- | --- |
| Stage 1 and 2 verified and reused | PASS | Stage 1 rebuild and Stage 2 release regression suite. |
| Architecture documented | PASS | Phase A decision and integration interfaces. |
| References assessed or limitations documented | PASS | Pinned source sections, licenses and reuse decisions above. |
| A genuine LLM executes registered tools | BLOCKED | This session lacks `OPENAI_API_KEY`. |
| Dynamic evidence retrieval | PASS | Mocked comparison and sensitivity cases take distinct native-tool trajectories. Live evidence is pending. |
| Multiple subquestions | PASS | Scripted comparison case validates three separate requirements. |
| Deterministic numerical claims | PASS | Scoped calculations, arm primitives, event boundaries, pending fact rejection and typed numeric references. |
| Trusted context immutable | PASS | Frozen context, registry identity check and rejected attempts to change case or horizon. |
| Case and temporal isolation | PASS | Release-wide Stage 2 regression and Stage 3 foreign-delivery/funnel checks. |
| Evidence references traceable | PASS | Cited results resolve through the ledger and evidence trace replay. |
| Pending results distinct | PASS | Pending facts rejected and published statuses materialized from Stage 2. |
| Fabricated identifiers rejected | PASS | Foreign source, delivery and unauthorized tool fixtures. |
| Structured validation | PASS | Native structured request verified on mock transport, exact header and conditional fields tested locally. |
| Corrections and execution limits bounded | PASS | Targeted patch, call, token, context, deadline and retry limit tests. |
| Runtime traces and usage | PASS | Recorded mock request/response IDs, usage, cost estimates, previews and validation events. |
| Critical automated tests | PASS | 112 passing tests in 52.332 s. |
| Real-model integration | BLOCKED | Credential preflight failed on the representative smoke command. |
| Stage 4 and 5 contracts documented | PASS | Typed service interfaces and handoff above. |
| Limitations disclosed | PASS | Service, semantic validation, and provider limitations listed here. |
| Credentials protected | PASS | Synthetic reflection and sensitive request ID rejection tests. |
| Released datasets unchanged | PASS | Before/after SHA-256 checks on all 131 tracked inputs. |
| Official development logging | PASS | Append-only project session and turn recorded in `log.txt`. Export the genuine coding rollouts through the documented workflow after the session closes. |

Semantic completeness and qualitative claims still require the independent Stage 6 evaluator. The Stage 3 result communicates the interpretation, evidence, and deferrals. It carries the official row shape with an unallocated budget. The hosted header discrepancy, production optimizer, visual and experiment services, scored run, and packaging remain downstream.
