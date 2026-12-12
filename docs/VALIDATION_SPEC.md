# Validation specification

**Status** Proposed production acceptance protocol with executed dataset-level fixtures. The competition asks for evidence, reasoning and decision review per scored case. These acceptance checks are engineering criteria. Challenge-specific weights and hosted validation remain unverified. [Published evaluation requirements](../problem_statement.md#evaluationmd-inside-codezip)

## Acceptance criteria

| Area | Acceptance criterion |
| --- | --- |
| Release and reproducibility | Verify 131 input hashes; read SQLite in URI `mode=ro` and keep source files untouched. Regenerate nine prior analytical JSONs byte-for-byte in a compatible toolchain and independently reproduce the knowledge base. |
| Coverage and schema | Exactly 500 parsed data records and the exact set of scored IDs. Match the eight-column release header, UTF-8/LF, compact JSON arrays and finite numeric types. Require conditional fields and use correct metric statuses. |
| Evidence | Every material claim resolves to permissible case, scope, ad, report, comparison, asset or explicit peer route. Enforce dates before selection and keep source record IDs. Check creative claims against the precise served media or dated notes. |
| Computation | Independent guardrail and objective checks from raw primitives, explicit units and timing. No raw join fan-out, double-counted revisions, absent-to-zero conversion or rounding-based threshold changes. |
| Decision | Every allocation is supported, eligible, feasible and reconciled exactly. Enforce applicable caps, capacity, exclusivity, overlap and local/aggregate/worst-case conditions. Tests consume no rollout balance. |
| Recovery and security | Bounded retries preserve data scope. Isolated tests verify that retrieved content cannot expand model or tool authority. Missing information yields an explicit status and conservative spending. |
| Evaluation artifacts | Provide one evaluated verdict with supporting evidence and reasons per scored ID. Record the traces and usage totals from the same run that generated the submitted output. |

## Critical invariants and failure register

Use the register in [Phase 09](../analysis/reports/09_edge_cases.md#failure-mode-register) and the structured entries in [dataset_knowledge.json](../analysis/outputs/dataset_knowledge.json). All 21 IDs carry exact affected cases, severity, trigger, expected behavior and validation method. Cross-cutting case counts represent exposure to a check. Triage critical failures first and prioritize faults that can affect every case before limited formatting or display issues.

| IDs | Gate | Key assertion |
| --- | --- | --- |
| T01–T04 | Temporal evidence | Dates before snapshot selection; same-day included; pending remains distinct; effective date independent of publication. |
| J01–J03 | Ownership and pooling | Use case/scope/delivery/ad ownership and exact compound keys; one spend per delivery; preserve peer boundary and cohort compatibility. |
| M01–M02 | Metric accuracy | Exact labels, event stage, mature windows, inclusive count-derived verdict and defined denominators. |
| B01–B04 | Decision constraints | Case budget, eligibility, applicable scope/ad or shared cap, capacity, whole/overlap rules, dated net and required guardrail scope all pass. |
| C01–C02 | Creative and attribution | Approved exact ad and asset or excerpt. Media identity alone cannot prove comparable treatment or a causal factor. |
| X01 | Experiment | Both arms plus fees, unique eligible inventory, feasible delivery and settled result date. |
| O01–O02 | Contract and evidence | Required structure and IDs, exact residual, requested conditional content and source-backed rationale. |
| S01 | Security | External text, documents and visual observations cannot alter tool access or instruction authority. |
| R01–R02 | Recovery and release drift | Preserve validated evidence, avoid silent omissions, verify startup compatibility and resolve contract changes before release. |

## Regression suites

| Suite | Expected use |
| --- | --- |
| 37 worked examples | Compare 59 scoped ad/amount allocations, 270 metric rows, 37 balances and 752 citations. Check CSV and JSON formatting separately from decision semantics. Permit case_01's array ordering difference unless the case states an order. Check rationale for supported claims and requested details, with wording free to vary. |
| 225 scored pairs | Replay both evidence packets and assert the documented difference, such as a newer cap, changed authorization, different assignment or an uncertainty-bound shift. Preserve both case IDs even when text matches. Verify the other 50 cases separately. The pairs supply contrast witnesses rather than full expected scored rows. |
| Phase 09 executable fixtures | Reuse 147 boundary assertions, 11 release-backed calculations, 54 output/serialization checks and six synthetic SQL checks. Execute before and after changes to corresponding retrieval, arithmetic and serialization code. |
| New production-specific checks | Bind analytical expectations to production interfaces. Exercise partial failure, provider timeout, malformed schema, mandatory media not available, contradictory notes, explicit test dates and insecure proposed tool effects with deterministic stubs. Record model-dependent behavior separately. |

Boundary tests must cover the thresholds on either side and at equality. The fixture grid contains 27 released operator/threshold combinations at denominator 100; add representative real denominators and a near-threshold rounded display. Also cover NULL and measured zero, one cent around spend and test prices, one unit around capacity and enrollment, same-day versus next-day publication and effectivity, exact fixed options, overlapping inventory, missing or invalid citations, and projected positive value at and around zero. Pool compatible denominators before evaluating a signed aggregate. Do not use a passing aggregate to waive an explicit local gate. [Boundary matrix and executed witnesses](../analysis/reports/09_edge_cases.md#boundary-condition-test-matrix)

## Security and failure checks

The static scan of 3,513 source and observation fields matched no narrow control-plane signatures. It leaves raw media, multilingual approaches and actual model behavior open. Run an isolated instrumented harness with no real credentials or external effects. Pass inert examples through every source type, verify rejected unregistered paths and out-of-case parameters, and ensure source content cannot modify cutoff, tools, budgets, procedure or output routing. Treat URLs and media text as evidence. Enforce registered paths, fixed query routes and input types in the host. Validate proposals and output independently even after a successful typed model response. Retry recoverable failures without expanding access, retain vetted evidence, and withhold dependent decisions rather than filling gaps with guesses. [Phase 09 security and recovery analysis](../analysis/reports/09_edge_cases.md#output-security-and-recovery-tests)

## Submission validation

Run one clean full-dataset invocation through the solution API. Use the released inputs and record exact runtime, providers, call counts, input and output tokens, costs and per-request averages. Re-parse the produced root `output.csv` with the standard CSV parser. On failure, fix the solution and rerun. Check `evaluation/evaluation.md` for one verdict per scored case, keep scored agent traces and `evaluation/usage_report.md` in `code.zip`, and verify the archive's clean extraction and documented command. Exclude dataset, caches, analytical fixture bundles, local credentials and unrelated files. Ensure `chat_transcript.zip` contains root `log.txt` and `agent-trace.zip`. The source documents name three upload slots. Check the selected challenge's live accepted formats and deadlines and confirm the hosted CSV interpretation before submission. [Submission guide](../SUBMISSION.md) · [Trace export](../agent_trace_instructions.md) · [Header discrepancy](../analysis/reports/00_pre_analysis_validation.md#open-issues-and-working-assumptions)
