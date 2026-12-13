# Stage 3 · Agent runtime and acceptance

**Overall status** ACCEPTANCE READY for Stage 3 with Fireworks AI. Live tool calling, structured synthesis, and evidence-backed checks passed on the three representative cases. Gemini generation remains unverified.

## Phase A · Architecture decision

Use a synchronous Python loop with one provider selected per run. The host binds the immutable Stage 2 request, serves compact evidence, owns arithmetic and output materialization, and records every dispatch and validation outcome. The model interprets the brief, chooses additional evidence, and produces a structured synthesis. Stage 4 and 5 use typed host interfaces.

| Option | Decision |
| --- | --- |
| Native provider and custom loop | Direct control over validation, retries, token limits and per-case traces. Accuracy relies on the same evidence and provider as either framework. A fake transport tests the provider boundary without network dependencies. |
| LangChain | Tool adapters and callbacks could improve portability. The runtime already has a dedicated registry and traces. Framework schemas and callback configuration add dependencies and another serialization boundary. |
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

Pinned required reference source sections were fetched through the GitHub connector. Licenses for the four required references and broader source findings are recorded in the [Stage 2 audit](../evidence/repository_audit.md#reference-repositories-at-inspected-revisions). LangGraph's MIT license was inspected in its public tree. Competition permission to vendor third-party code was unverified. All runtime code is local and independently implemented.

The [GPT-5.4 mini model page](https://developers.openai.com/api/docs/models/gpt-5.4-mini) lists tool calling and structured output support and standard rates of USD 0.75 input, 0.075 cached input, and 4.50 output per million tokens. The default is the listed snapshot `gpt-5.4-mini-2026-03-17`. [Chat Completions API](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) documents request fields and usage. Other models can be selected by the host. Unverified rates yield an unknown estimate.

Phase A gate passed. At baseline 96 regression tests ran in 57.419 s. Stage 1 rebuilt byte-for-byte and verified 131 release hashes. The older Stage 2 benchmark was reviewed for page sizing and will not be rerun as an orchestration benchmark.

## Phase B · Implementation

| Path | Interface |
| --- | --- |
| `code/main.py` | Development entry point for selected cases or the 37 samples. A supplied trace path creates a new JSONL file. Standard output is the default. |
| `code/agent/provider.py`, `gemini.py`, `config.py` | Injectable `Model` protocol for Fireworks, OpenAI and Gemini, native tools and structured output, response/request IDs, sanitized errors, shared timeouts and bounded retries, and project-root configuration. OpenAI receives `store=false`. |
| `code/agent/model_tools.py`, `relational.py`, `temporal.py`, `tools.py` | Ten controlled evidence routes, compact projections, exact headroom and count boundaries, observed comparison primitives, and an opt-in one-delivery funnel snapshot view. Reuses Stage 2 revision selection and bound SQL. |
| `code/agent/runtime.py`, `code/prompts/stage3.md` | Immutable trusted context, baseline request/guardrails/constraints, verbatim multi-requirement interpretation, dynamic native calls, case-local deduplication, and bounded field-level repair. |
| `code/agent/synthesis.py` | Typed internal answers, exclusions and published row. The host resolves numeric facts and cited records, reconstructs comparison findings, materializes guardrails, and validates the published result independently of the model. |
| `code/agent/services.py` | Host-owned optimizer, inspection, creative comparison and experiment interfaces. |

The initial four Stage 3 tests passed in 0.873 s. The scripted comparison and sensitivity runs used different model-selected reads. The tool-replay check reproduced the returned evidence on a fresh reader. Baseline evidence reached the scripted model for all 37 samples. Tool projections for two unfiltered sample metric pages exceeded the preview limit. The runtime returns an explicit size error and accepts narrower pages. It can shrink oversized baseline pages before continuing.

### Running and reading the result

Python and its standard library supply the runtime. The transport and read-only evidence layer were tested with Python 3.14.4. Fireworks uses `ORCHESTRATE_PROVIDER=fireworks` and `FIREWORKS_API_KEY`, Gemini uses `ORCHESTRATE_PROVIDER=gemini` and `GEMINI_API_KEY`, and OpenAI uses `ORCHESTRATE_PROVIDER=openai` and `OPENAI_API_KEY`. The CLI reads the repository-root `.env` regardless of working directory, with the process environment taking precedence. It treats values as literals and rejects malformed assignments and duplicate names. The supported settings include `ORCHESTRATE_MODEL`, `ORCHESTRATE_REASONING_EFFORT`, `ORCHESTRATE_TIMEOUT_SECONDS` and `ORCHESTRATE_RETRIES`. Select `--max-estimated-cost-usd` to bound expenditure on a priced Fireworks model, and use `--corrections`, `--context-bytes` and `--preview-bytes` when the smoke profile requires explicit limits.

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

The original 37-case scripted structural smoke produced 37 validated development decisions in 0.807 s wall time. Median and p95 per-case time were 20 and 34 ms. It recorded 74 scripted model calls, 148 tool invocations and 111 Stage 2 reads, with 648 ms in Stage 2 dispatch. The original OpenAI live smoke reached credential preflight and exited before any provider request. The subsequent Gemini verification appears below.

Earlier negative checks found two fixture errors. The pending sample held a secondary result, and a scripted summary used a number word its own test should avoid. The corrected fixtures point to the actual pending report and use descriptive prose.

| Acceptance criterion | Status | Evidence |
| --- | --- | --- |
| Stage 1 and 2 verified and reused | PASS | Stage 1 rebuild and Stage 2 release regression suite. |
| Architecture documented | PASS | Phase A decision and integration interfaces. |
| References assessed or limitations documented | PASS | Pinned source sections, licenses and reuse decisions above. |
| Gemini API authentication and model access | PASS | Authenticated model catalog and synthetic token-counting requests succeeded. |
| A genuine LLM executes registered tools | PASS | Fireworks exercised live function calls, tool continuations, and structured decisions. |
| Dynamic evidence retrieval | PASS | Fireworks selected comparison and calculation tools for the Boston and Seattle case. Eligibility-driven metric retrieval supplemented the sensitivity and profitability runs. |
| Multiple subquestions | PASS | The live results distinguished comparisons, pending evidence, sensitivity, cross-market profitability, and deferred rollout or creative tasks. |
| Deterministic numerical claims | PASS | Scoped calculations, arm primitives, event boundaries, pending fact rejection and typed numeric references. |
| Trusted context immutable | PASS | Frozen context, registry identity check and rejected attempts to change case or horizon. |
| Case and temporal isolation | PASS | Release-wide Stage 2 regression and Stage 3 foreign-delivery/funnel checks. |
| Evidence references traceable | PASS | Cited results resolve through the ledger and evidence trace replay. |
| Pending results distinct | PASS | Pending facts rejected and published statuses materialized from Stage 2. |
| Fabricated identifiers rejected | PASS | Foreign source, delivery and unauthorized tool fixtures. |
| Structured validation | PASS | The Gemini and OpenAI native request formats passed mock transport checks. Exact output shape, conditional fields and host validation were tested locally. |
| Genuine native tool calling and structured generation | PASS | Real Fireworks synthetic tests covered required and optional function calls and schema-constrained synthesis after a tool response. |
| Corrections and execution limits bounded | PASS | Targeted patch, call, token, context, deadline and retry limit tests. |
| Runtime traces and usage | PASS | Recorded live response IDs, actual usage, cost estimates, previews, validation events, and replayable evidence. |
| Critical automated tests | PASS | See the final Fireworks regression record below. |
| Real-model integration | PASS | The three Fireworks smokes below were checked against cutoff-visible source evidence and the worked rows. |
| Stage 4 and 5 contracts documented | PASS | Typed service interfaces and handoff above. |
| Limitations disclosed | PASS | Service, semantic validation, and provider limitations listed here. |
| Credentials protected | PASS | Synthetic reflection and sensitive request ID rejection tests. |
| Released datasets unchanged | PASS | Before/after SHA-256 checks on all 131 tracked inputs. |
| Official development logging | PASS | Append-only project session and turn recorded in `log.txt`. Export the genuine coding rollouts through the documented workflow after the session closes. |

Semantic completeness and qualitative claims still require the independent Stage 6 evaluator. The Stage 3 result communicates the interpretation, evidence, and deferrals. It carries the official row shape with an unallocated budget. The hosted header discrepancy, production optimizer, visual and experiment services, scored run, and packaging remain downstream.

### Gemini integration and live checks

`gemini-3.8-flash` is the default because the configured key could access the stable Flash model designed for agentic workloads. Google lists native function calling, structured outputs, `low`, `medium` and `high` thinking, 1,048,576 input tokens and 65,536 output tokens. The authenticated catalog returned 70 models on one page and confirmed the selected model and limits. [Gemini 3.8 Flash](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash) · [Models API](https://ai.google.dev/api/models)

The adapter sends native declarations and uses a schema-constrained finalization function during discovery. This keeps evidence selection and draft generation in the same bounded loop. Corrections use the native JSON schema response format without tools. The runtime sends each group of tool responses in call order and retains the exact signed Gemini model turn in memory for continuation. Signatures do not enter the persisted trace. Observed input, output, thinking, cached and tool-input counts remain distinct when reported. The runtime uses a conservative allowance to enforce limits when actual usage is missing. [REST generation reference](https://ai.google.dev/api/generate-content) · [Structured outputs](https://ai.google.dev/gemini-api/docs/structured-output)

The live synthetic request sent invented text and generic tool declarations to the non-billed token-count endpoint. It returned HTTP 200 and **1,536 input tokens in 354 ms**. This verifies model access, authentication, and parsing of a real provider token count. The request did not generate text or execute a function. Inference usage, per-case latency, retries, and a measured 500-case estimate are unavailable. Any extrapolation from the token-counter input would omit evidence sizes, call counts, thinking, and generated output. [Billing FAQ](https://ai.google.dev/gemini-api/docs/billing#is-gettokens-billed)

HackerRank permits choosing AI tools. Its published guidance did not establish permission for Google's unpaid product-improvement and human-review processing of the campaign release. Google describes different data use for paid services, including limited safety logging. Only synthetic data was sent. The project key alone did not establish the billing tier or active limits, and the signed-in billing view was unavailable. No billable generation, billing changes, or competition upload occurred. Google lists a free option for this model. December standard paid rates per million tokens are USD 0.75 input, 0.075 cached input and 3.75 output including thinking. Quota sufficiency for additional development, multimodal work, evaluation or all 500 requests is undetermined. [HackerRank Orchestrate rules](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate) · [Google data terms](https://ai.google.dev/gemini-api/terms) · [Rates](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.8-flash) · [Project limits](https://ai.google.dev/gemini-api/docs/rate-limits)

| Representative case | Genuine model result |
| --- | --- |
| `case_01` · comparison, pending result and creative test | BLOCKED before transmission. |
| `case_03` · fixed-denominator sensitivity and rollout | BLOCKED before transmission. |
| `case_12` · profitability | BLOCKED before transmission. |

The repository template contains empty credential values. The actual `.env` has owner-only permissions and is ignored alongside local variants. An exact in-memory check found the configured key in neither reachable Git history nor non-ignored workspace files. Submission archives were absent. The typed Stage 4 and Stage 5 interfaces remain available.

The final regression passed **121 tests in 57.571 s**, including 9 Gemini and configuration tests and all 112 prior tests. The Gemini tests covered parallel call order, replayed signatures, targeted JSON correction, absent usage metadata, transient and permanent errors, limits and credential reflection. The analytical rebuild and separate before/after checks verified all 131 original dataset hashes. Existing SQLite test helper warnings did not affect assertions.

### Fireworks integration and verification

The direct OpenAI-compatible [Fireworks Chat Completions endpoint](https://docs.fireworks.ai/api-reference/post-chatcompletions) reuses the existing tool-call parser, retry and timeout controls, and host validation. It sends Standard serverless traffic and rejects context overflow. The adapter records provider-reported input, cached, completion and reasoning tokens. Reasoning is a subset of completion tokens for billing. Private reasoning text is excluded from runtime traces. Each optional spend cap reserves estimated cost across all cases and HTTP attempts before requests are sent, using an uncached serialized-input allowance and the output token ceiling.

The official [GPT-OSS 120B listing](https://fireworks.ai/models/fireworks/gpt-oss-120b) gives a 131,072-token context window and Standard rates of USD 0.15 input, 0.015 cached input and 0.60 output per million tokens. The requested model returned HTTP 404 with a model unavailable message on the configured account. [GLM 5.3 Flash](https://fireworks.ai/models/fireworks/glm-5p3-flash) and [DeepSeek V4.1 Flash 1017](https://fireworks.ai/models/deepseek-ai/deepseek-v4p1-flash-1017) both passed genuine synthetic completion, JSON schema generation, required and optional function calls, and structured synthesis after a tool response. [Serverless prices](https://fireworks.ai/pricing) · [Tool calling](https://docs.fireworks.ai/guides/function-calling) · [Structured outputs](https://docs.fireworks.ai/structured-responses/structured-response-formatting)

HackerRank permits participant-selected AI tools, publishes the inputs openly, and identifies the performance data as synthetic. The local dataset matched the official release tree, and the live runs supplied only the case request and selected cutoff-visible evidence. Direct serverless inference uses Fireworks' documented no-training and no-persistent-content policy, with account-isolated prompt computation cached for up to 24 hours. The selected endpoint and open serverless models avoid third-party routing and stateful conversation storage. [Competition rules](https://help.hackerrank.com/articles/3728112689-hackerrank-orchestrate) · [Public starter and dataset](https://github.com/interviewstreet/hackerrank-orchestrate-december26) · [Fireworks data handling](https://fireworks.ai/blog/what-zero-data-retention-means-at-fireworks) · [Fireworks Trust Center](https://trust.fireworks.ai/faq)

Fireworks limits serverless usage per account and model across total prompt, uncached prompt and generation tokens per minute. The shared transport handles HTTP 429 and 503 within retry and time limits and honors Retry-After. Published adaptive ceilings do not establish the account's current effective rate. [Serverless rate limits](https://docs.fireworks.ai/serverless/rate-limits)

The first GLM live pass consumed the whole completion ceiling in thinking before returning its required interpretation call. A follow-up probe showed GLM 5.3 is thinking-only and rejects disabled reasoning. Numeric reasoning budgets passed the native tool probe. After the capped requests returned tools, observed errors included evidence overretrieval, missing final turns, fabricated identifiers, invalid fact paths, and unsupported candidate exclusions. The host retained its validation, reserved synthesis and repair turns, and made the retrieved source IDs, exact fact references, and supported exclusion reasons explicit. Fireworks interpretation sees the exact request and brief first. The full baseline is available for evidence selection. [Reasoning controls](https://docs.fireworks.ai/api-reference/post-chatcompletions)

DeepSeek V4.1 Flash 1017 is the selected Fireworks model. Its standard input, cached input, and output rates are USD 0.30, 0.006, and 1.20 per million tokens. The adapter uses its supported no-thinking mode. The live tool and synthesis traces retain authorized citations and usage. Focused eligible-market reads, the exact tolerance check, and deterministic ranking by the unrounded historical net contribution ratio addressed semantic failures that schema validation alone could miss. Summary-only repairs resend only the rejected summary and preserve its fact paths, citations, and decision fields. OpenAI and Gemini retain their existing provider paths.

| Case | Independent acceptance check | Model calls | Tool invocations | Input / cached / output tokens | Wall time | Estimated USD |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| `case_01` | Both Boston arms were reconstructed from `ab-test_01`. The video cost USD 6 per order with a 12% uninstall rate and missed the 10% limit. Text cost USD 9 at 4%. Seattle text retained a pending secondary result and no authorization. The opening-shot test and rollout were deferred. | 4 | 6 | 84,444 / 16,384 / 1,121 | 7.834 s | 0.021862 |
| `case_03` | The cited boundary was for `scope_76` / `ad_08`, which had 19 qualifying units and 4 late orders on 23 reviews. Its maximum was 1 late order. The guardrail-passing Chicago candidate was `ad_06`, and Twin Cities had zero booking room. | 2 | 5 | 42,614 / 25,364 / 1,006 | 4.823 s | 0.006534 |
| `case_12` | The confirmed winners passed the secondary limit. The deterministic order was Midwest `ad_53` at USD 5.39 in net contribution per media dollar, then Northeast `ad_53` at USD 4.70. | 2 | 6 | 47,664 / 26,132 / 702 | 3.720 s | 0.007459 |
| Total | No provider retries or reported thinking tokens on these successful runs. | 8 | 17 | 174,722 / 67,880 / 2,829 | 16.377 s | 0.035855 |

The semantic review independently queried the release SQLite records with cutoff, case, placement, and outcome or secondary-label filters. It matched the submitted Stage 3 metric rows against the worked witnesses and replayed all 14 Stage 2 records from the selected traces. No funding was committed. The successful cases came from successive verification runs as defects were corrected. Earlier failed and structurally valid but semantically incorrect attempts remain in their development traces. The selected trace files are `/tmp/orchestrate-stage3-fireworks-targeted.jsonl` for `case_01`, `/tmp/orchestrate-stage3-fireworks-prefetch.jsonl` for `case_03`, and `/tmp/orchestrate-stage3-fireworks-ranking-recheck.jsonl` for `case_12`.

Using provider-reported usage and published rates, all Fireworks campaign and synthetic requests totaled approximately **USD 0.71** in estimated spend, including exploratory runs. The successful samples average to about **USD 5.98 and 45.5 minutes sequentially for 500 cases**. Scaling the observed per-case minima and maxima gives about **USD 3.27–10.93 and 31–65 minutes**. The estimate is for the Stage 3 text workflow. It depends on case complexity, cache hits, rate limits, and retries, and excludes later optimization, media analysis, independent evaluation, and submission packaging.

All 131 original release hashes matched. A credential scan found no Fireworks key in reachable Git objects or non-ignored workspace files. The repository-root `.env` remains owner-only, and only the provider and model assignments were changed. The current model can be selected with `ORCHESTRATE_PROVIDER=fireworks` and `ORCHESTRATE_MODEL=accounts/fireworks/models/deepseek-v4p1-flash-1017`. Stage 4 was outside this run.

The final offline regression passed **129 tests in 47.950 seconds**, including eight Fireworks tests and all prior Gemini, OpenAI, and evidence checks. The analytical rebuild reproduced all published audit outputs byte-for-byte. The Stage 2 release test replayed 5,371 calls across 537 requests.
