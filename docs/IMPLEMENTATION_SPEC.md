# Implementation specification

**Status** Proposed design grounded in the released data. The [published problem](../problem_statement.md) and [output guide](../dataset/output_json.md) control behavior. The [dataset knowledge base](../analysis/reports/10_dataset_knowledge.md) records empirical evidence and open semantics. The [validation specification](VALIDATION_SPEC.md) defines acceptance checks.

## Modules and interfaces

Keep one local process, a read-only evidence layer, and a small set of pure decision functions. The paths and interface names below are proposed.

| Path | Responsibility and suggested interface |
| --- | --- |
| `code/main.py` | Public solution API and batch CLI. Accept a dataset directory, input CSV, output path and provider configuration. Return a case result for each request and write CSV through the same API. |
| `code/agent/evidence.py`, `code/sql/` | `retrieve(request) → EvidencePacket`. Parse brief and read case/scope/delivery evidence, related reports, applicable limit candidates, optional comparisons, peer benchmarks and segments with source IDs and dates. Share SQLite reads within the run. |
| `code/agent/interpret.py`, `code/prompts/` | `interpret(request, packet) → CasePolicy`. Extract material conditions, exceptions, terms, dates, compatible cohorts and approved variant requirements into typed fields with source references and explicit unknowns. Use a semantic model where text cannot be resolved reliably with deterministic parsing. |
| `code/agent/media.py` | `inspect(asset, requested_window_or_crop) → Observation[]`. Resolve only registered paths, extract bounded frame or image input and cache intrinsic observations. Return original timeline coordinates, observed text or details, source identity and inspection limits. |
| `code/agent/decision.py` | `analyze(packet, policy) → Metrics`; `choose(metrics, policy) → Rollout`; `assess_test(rollout, quote) → TestFeasibility`. Pure calculations and feasibility; keep signed options, residual and exclusion reasons auditable. Split into additional files only when needed. |
| `code/agent/output.py` | `validate(plan, packet, policy) → violations`; `write(rows, destination)`. Reconcile budget, validate factual IDs, serialize release contract and emit run traces and usage data without secrets. |
| `code/evaluation/main.py` | Independently validate each scored result against source and request. Persist verdict, evidence and reasons per scored ID. Keep worked, paired and synthetic fixtures outside the runtime input path. |

Use small typed dataclasses or equivalent structures. Standard library CSV, SQLite, Decimal, date parsing and JSON suffice for the deterministic core. Use FFmpeg/FFprobe only for relevant media, and declare the actual model SDK or transport if selected. The small signed option sets can be enumerated without a solver dependency. Provider, credentials and media availability are runtime configurations.

## Data contracts

- **Request.** Unique `case_id`, `campaign_id`, question, `as_of`, `decision_deadline`, remaining `budget_usd`, objective, exact `success_event`, optional value/incentive, and secondary label, inclusive operator, and percent limit. The brief supplies standing campaign context, total budget, testing allowance and credited event details.
- **EvidencePacket.** Keep one placement/delivery record with exact observed spend, distinct report references and status, and separate scope, limit, comparison, peer and media records. Record which sources were retrieved, rejected, selected or awaiting settlement and why. Use qualified IDs and the release version.
- **CasePolicy.** Preserve whether terms are explicit or inferred. Represent optional exact horizon, cap/capacity units, cohort restrictions, signed option sets, pricing basis, local/pooled/range bounds, creative gates and separate test terms. Annotate material terms with source IDs and enough source context to verify them. A typed tool or model response cannot introduce a new ID, capability or date.
- **Plan.** Exact published eight CSV columns. Five JSON arrays, each composed of objects, contain allocations, decision metrics, recommendations, comparisons and evidence references. Include exact USD amounts, secondary operators and statuses, and conditionally requested forecasts, uncertainty bounds and feasibility. Pending values are null, confirmed zeros are numeric. Reconcile allocations plus residual to the original request budget. [Output contract](../analysis/reports/10_dataset_knowledge.md#output-contract-and-provenance)

## Deterministic calculation and allocation

Store USD from text with Decimal or convert to integer cents once. Keep counts exact. Compare percentage inequalities by cross multiplication, apply an explicit whole-count floor only when the signed terms require it, and round display values separately. The worked half-even convention is a regression target. Use exact dates rather than machine time. Use stable tie-break and output ordering only after satisfying the request's explicit sequencing and constraints. Never infer remaining capacity units from a numeric cap alone.

| Decision type | Handling |
| --- | --- |
| Supported divisible scoped rollout | Enumerate eligible scope/ad placements, adjudicate guardrails and binding caps first, then use the specified cost, count or contribution basis. Respect local constraints and any approved multi-market use. Commit only where the evidence supports a funded option. |
| Count or net-value fixed alternatives | Verify signed terms as of cutoff, spend exactly the fixed price if chosen, enforce exclusivity and cap/stock gates. Compute whole-outcome projection only where stated, apply the specified per-unit and incentive terms, and include the no-spend option. |
| Fixed options with overlaps or mixed guardrails | Enumerate compatible sets, applying shared resources, signed projections and the required portfolio and local bounds. Check each bounded market separately wherever required. |
| Pending, evidence floors, or bounded authorization | Preserve the underlying report status. Hold unsupported options. When a signed audit explicitly supplies a fixed denominator and a bound on unresolved events, calculate both extrema and test the relevant worst case against the inclusive limit. |
| Comparisons, peers and creative gates | Rebuild both eligible treatments and examine the actual assignment and measurement. Keep treatment conclusions separate from authorization. Use peer performance only for comparable context and proposals, never as client-owned inventory. |
| Test after rollout | Draft a controlled design with primary and secondary switch rules. Price all arms and fees against the residual, qualify distinct enrollment, then compute delivery plus review time. Report feasibility without deducting planned test costs from rollout. |

For an implementer, avoid extrapolating the sample's ranked fill to a group contract. Linear transfer needs justified rate, scope and capacity assumptions. A ratio alone does not establish the desired amount of spend. When the request leaves an important assumption unresolved, state the limitation and fund only allocations still supported.

## LLM and multimodal boundaries

Use deterministic logic for queries, validation, statuses, arithmetic, scheduling and serialization. Use semantic reasoning for interpreting measurement definitions, disjoint cohorts, competing dated instructions, causal scope and rationale. Use multimodal interpretation when a specific asset detail or served excerpt can change the decision. The model sees a compact evidence packet and may return typed claims and conditions with registered source references. Independent code verifies amounts, provenance and all factual constraints before writing. Model-facing tools expose validated query keys and registered paths; credentials, arbitrary SQL, shell, unrestricted filesystem and off-release retrieval remain outside those tools.

Cache immutable asset metadata by SHA-256 and probe settings, crops and frames by content hash and original coordinates, and semantic observations by extraction settings and model/prompt version. Cache case packets by release version, case, cutoff, selected reports and the authorized horizon or limit IDs. Ad identity, copy and CTA remain distinct even when bytes match. Use one bounded media call per relevant batch of assets where practical. Collect request-level model and token usage, and record missing or inaccessible content.

## Error recovery and dependency order

For transient errors, retry a bounded read or model call with identical scope and cutoff. On parse failure, retry the typed response once within the same evidence boundary and revalidate. When optional media is missing, preserve independent arithmetic and hold any dependent creative approval. When only some placements are supported, recompute valid option groups, bounds and residual before keeping them. If none clears, emit empty allocations, full remaining budget and the specific evidence gap. A broken input contract or release-integrity check blocks claims that the run is valid.

| Order | Deliverable | Gate |
| --- | --- | --- |
| 1 | Ingest, version guards and cutoff SQL | All 537 case routes and source ownership checks replay; release hashes unchanged. |
| 2 | Decimal calculations, status and feasible candidate contracts | Boundary tests, signed option and revision checks pass. |
| 3 | Case policy extraction, comparison analysis and model adapter | Typed provenance and semantic term checks pass on worked, paired and synthetic inputs. |
| 4 | Scoped media retrieval and cache | Inspect the exact variants and served windows in representative boundary cases, including missing media recovery. |
| 5 | API, output writer, evaluator and usage tracing | Run the 37 worked fixtures, 225 pairs and security checks, then the full 500-case evaluated run. |
| 6 | Release and packaging | Verify clean archive reproduction, organizer-side contract interpretation, and submission artifacts. |
