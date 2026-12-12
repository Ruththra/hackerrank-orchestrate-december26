# Phase 10 · Dataset knowledge base

**Readiness: PASS for production development.** The released data, joins, calculations, decision patterns and regression witnesses are sufficiently mapped to start implementation. Hosted CSV acceptance, provider selection and the evaluated scored run remain open.

The [machine-readable knowledge base](../outputs/dataset_knowledge.json) collects typed column metadata and DDL, 27 join profiles, 18 formula references, 30 campaign profiles, 14 scored decision patterns, the contract and the complete failure register. The [implementation specification](../../docs/IMPLEMENTATION_SPEC.md) and [validation specification](../../docs/VALIDATION_SPEC.md) turn these findings into a build order and acceptance checks.

Read statements as **published requirements**, **empirical findings** from release data or replay, **proposed architecture**, or **unresolved semantics**. The published contract and case-specific instructions govern decisions. Observed patterns organize development and testing.

## Release and retrieval reference

The release has 131 files, including eight single-table SQLite databases, 30 campaign briefs, two request CSVs, a worked output and a blank template, the JSON field guide, 60 JPEGs and 28 MP4s. There are 500 scored cases, 37 worked samples, 207 client ads and 14 peer ads. The schema declares primary keys, local UNIQUE/CHECK constraints and autoindexes, with no views or foreign keys. The relations below were measured against the release. [File inventory](01_dataset_inventory.md) · [Declared columns and constraints](02_database_schema.md) · [Relationship matrix](04_data_relationships.md)

| Database | Rows | Identity and evidence rules |
| --- | ---: | --- |
| `case_scopes` | 1,239 | `scope_id`; link by request `case_id`. Check exact region, audience, language, platform/channel, devices and eligibility. NULL cap means absent ceiling; zero means no spend. Detached scopes have no case ID. |
| `ads` | 221 | `ad_id`; assert expected campaign and client source for funding. Keep copy, CTA and ordered newline media references. Peer campaign association supplies context. |
| `delivery_report` | 2,155 | `delivery_id`; join exact scope and ad, and include `delivery_date <= as_of`. Spend and engagement occur once per delivery. |
| `outcome_reports` | 4,571 | `report_id`; unique delivery/event/publication. Match exact `success_event` and stage `outcome`; read definition, count and settlement. |
| `secondary_reports` | 2,193 | `report_id`; unique delivery/metric/publication. Match exact guardrail label and keep numerator, denominator, window and pending date. |
| `ad_limits` | 792 | `limit_id`; series by exact scope/ad. Keep spend, capacity, reason and publication/effectivity. Null capacities, signed overrides and future versions have different meanings. |
| `ab_tests` | 210 | Composite comparison/arm/delivery identity. Arm IDs recur across 98 comparisons. Filter membership by report date and rebuild effects from matching delivery evidence. |
| `video_segment_metrics` | 594 | `segment_report_id`; link by delivery and apply publication cutoff. Preserve original-video offsets, playback counts and CTA counts at interval grain. |

The reliable funding path is request → case scope → delivery → campaign-owned ad, with independently selected report versions. Attach databases in read-only mode and bind case-specific parameters. Filter publication on or before `as_of` **before** selecting each latest exact-label report. A newer pending or downward revision can replace an older favorable number. Keep child aggregates separate, and use exact scope plus ad for limits. For visible limits, apply effective date against the authorized horizon and order by latest applicable effective date, then latest publication. Read `reason` for expiry, supersession, units or shared scope. Surface conflicting equal-precedence records if they arise. The release has no ties in that precedence, but no universal future rollout start rule. [Executed cutoff SQL](04_data_relationships.md#safe-retrieval-sequence-and-tested-sql)

The 2,155 deliveries include 45 detached peer records. The client cutoff route preserves **2,110** deliveries and **$1,082,927.31** historical spend. Exact-label raw joining still repeats spend in 87 cases and gives **$1,143,938.89**. The all-label raw join gives **$3,074,810.93**. The 68 published future-effective limits in this release all begin after the corresponding case deadline. The tested horizon choices of cutoff and deadline therefore select the same versions here. Publication and effectivity still need independent checks. [Quality evidence](03_data_quality.md) · [Executed replay](09_edge_cases.md)

## Metric reference

Let `S` be observed media spend, `Q` qualifying outcomes, `N/D` the secondary counts, `L` the percent threshold, `x` proposed media spend, `v` unit contribution and `c` a separately applicable incentive.

| Reference | Calculation and applicability |
| --- | --- |
| F01–F04 | Cost `S/Q` for positive `Q`; count `sum(Q)` across compatible disjoint grain; rate `100 N/D` when `D>0`; pool `sum(S)/sum(Q)` and `100 sum(N)/sum(D)`. |
| F05–F06 | Historic net `Q(v−c)−S`; net per media dollar `net/S` for positive spend. At fixed spend and unit terms, one reversed outcome reduces value by `v−c`. |
| F07–F08 | For signed projection terms, `floor(xQ/S)` whole units where required, then `projected units × (v−c)−x`. Use the exact dated term and whole option. |
| F09–F10 | Residual `budget−sum(x)`. Test the exact inclusive bound by comparing `100N` and `LD`. Integer upper allowance `floor(LD/100)`; lower requirement `ceil(LD/100)`. |
| F11–F12 | Proposed test cost `sum(arm costs)+fee`; assess against residual. If parallel, delivery days are the max per-arm ceiling of enrollment divided by throughput. Add review days using the quote's date convention and validate unique enrollment. |
| F13–F14 | Pool signed projected counts where authorized and check any separate local rule. Linear transfer `xQ/S` and `xD/S` is a conditional assumption when supporting evidence permits it. |
| F15–F18 | Worked display at hundredths half-even; comparable lift `100(Q_t/Q_c−1)` with valid exposure and positive control; segment CTA per 100 starts and delivery CTR per 100 impressions; stated minimum evidence requires confirmed `Q >= minimum`. |

Compare exact unrounded primitives. All 270 worked metrics reproduce with half-even display; half-up changes ten values. The release prescribes no universal display precision beyond the output encoding. A measured zero is numeric 0. Zero denominator yields null ratio and limit verdict; zero outcomes also make cost per outcome undefined even if the count is confirmed. Preserve `confirmed`, `pending`, `unavailable`, `partial_window`, and `projected` as defined by the guide. A settlement date does not supply a settled count. A worst-case gate can use a separately documented bound without changing a pending report's status. [Formula witnesses and units](05_business_metrics.md#formula-reference) · [Published field statuses](../../dataset/output_json.md#decision_metrics_json)

For playback, retention is `100 × ends / starts` and drop-off is `100 × (starts − ends) / starts`; both require positive starts. A CTA click rate is an interaction measure and its denominator is the segment's own starts. Adjacent segments can contain the same audience. [Playback calculations](06_creative_analysis.md#video-playback-evidence)

## Decision sequence and case exceptions

1. Read the request and brief. Resolve credited unit, exact secondary label/window, operator, budget and dated exceptions. Select case-owned inventory and relevant references at cutoff.
2. Compute settlement and measurement checks, primary and secondary metrics, and compatibility. Evaluate eligibility scope by scope before ranking and keep reasons for rejected alternatives.
3. Apply current individual and shared limits, verified capacity units, booking rules and creative approval. Distinguish a zero limit, missing cap, future capacity, and an explicit group ceiling.
4. Select a feasible funded plan on the requested objective and evidence. Consider no spend or partial spend. Treat bookings as whole choices when signed, exclude overlaps, apply dated economics and explicit rounding, and calculate each required pooled and local constraint independently. A supplied fixed audit can establish worst-case eligibility by bounding unresolved units.
5. Use completed comparisons with both arms and actual assignment/treatment. Suggest a follow-up only as supported by the request and evidence. Separate proposed test cost and timing from rollout. Reconcile every dollar and cite all material claims.

The 37 worked examples reconcile 59 allocation triples, 270 metric rows, 37 balances and 752 citations. In `case_01` the replay orders Seattle first, while the sample orders Boston first. The same amounts go to the same scoped placements. The observed ranked fill explains the samples; cases with fixed options, shared caps, positive net, pooled guardrails or mandatory creative clearance have additional constraints. [Worked example analysis](07_worked_examples.md)

Three regression witnesses show how the sequence changes a decision. The Starbucks standalone pair clears 4/40 overall, while an added 12% market cap rejects Seattle's 3/20. The Stripe fixed 100-checkout audit yields worst cases of 2% and 3% at a 2% cap. Postman's accelerated quote fits cash and timing in two cases, with the qualifying inventory falling from 17 to 13 per arm against a minimum of 16. [Paired cases and sources](09_edge_cases.md#paired-case-regression-contrasts)

## Campaign context

Numbers are brief total/testing USD. The knowledge JSON keeps all 30 full qualifying definitions, brief deadlines, market context, exact request-level secondary labels/operators and thresholds, objective counts, and source links. Treat the summaries below as context to read alongside the request.

| Campaign | Total / test | Credited unit and key operating constraint |
| --- | ---: | --- |
| 01 IKEA | 600 / 300 | Confirmed eligible anchoring-kit request in NYC/Chicago; check dresser cohort and safety artwork. |
| 02 Target | 650 / 320 | Net fulfilled featured Apple units in Twin Cities/Chicago; SKU, returns and late gifts matter. |
| 03 Starbucks | 580 / 280 | First attributed paid fulfilled app order in Boston/Seattle within install/order windows; uninstall and actual pickup excerpt. |
| 04 Cadbury | 640 / 320 | Confirmed eligible gift claim in Greater London/West Midlands; permitted poster, fulfillment and promotional deadline. |
| 05 Postman | 560 / 280 | Intended PDF received by an eligible US/Canada downloader; edition, audience and delivery delay. |
| 06 AT&T | 700 / 350 | One eligible DFW/Houston household with four distinct active lines and completed ports; seven-day wait and priced creative clearance. |
| 07 DailyObjects | 460 / 230 | Retained compatible Stack Leatherette order in Mumbai/Delhi NCR; device fit and stock. |
| 08 Apple | 780 / 390 | First eligible supported-device trade-in estimate in CA/NY; condition validation and cleared render. |
| 09 Samsung | 620 / 310 | Retained Fold8 switcher household in CA/TX; return window and household assignment. |
| 10 NVIDIA | 800 / 400 | First confirmed assigned AI factory guide delivery in Northeast/West Coast; forms and delivery are distinct. |
| 11 Barnes & Noble | 440 / 220 | Kept eligible playset order in Northeast/Midwest; late delivery/returns and net contribution. |
| 12 Ramp | 770 / 380 | Attended qualified demo per company in Northeast/West Coast; company-share floor differs from no-show ceiling. |
| 13 Fanout | 560 / 280 | First confirmed dual-channel cross-post per eligible workspace Eastern/Pacific; text-only creative and publication maturity. |
| 14 DraftKings | 600 / 300 | Eligible attributed first app open; designated exercise cohort and approved message. |
| 15 Red Bull | 720 / 360 | Fulfilled featured multipack in Greater London/West Midlands; stock and fulfillment timing. |
| 16 Amul | 450 / 220 | Receipt-verified paid purchase per eligible code in Parbhani/Nashik; storefront address and crop permission. |
| 17 Renault | 810 / 420 | Attended eligible Kangoo E-Tech drive per business in Greater London/West Midlands; correct trim and slot. |
| 18 Amazon | 640 / 320 | First eligible fulfilled grocery basket in Atlanta/Chicago; substitutions, delivery ZIP and offer credit. |
| 19 Flipkart | 670 / 330 | First eligible delivered app order in Hyderabad/Pune; locale, caption, CTA and serviceable pin code. |
| 20 Nike | 540 / 270 | Retained Air Monarch IV order in CA/NY; visual SKU clearance and returns. |
| 21 PUMA | 740 / 370 | First fulfilled app order in CO/TX after attributed install; uninstall window and drop timing. |
| 22 CHAGEE | 480 / 240 | Fulfilled featured tiramisu pickup in LA/Orange County; flavor, stock and order deduplication. |
| 23 Stripe | 620 / 310 | First assigned test-mode checkout Eastern/Pacific; routing label and bounded audit when specified. |
| 24 Lovable | 600 / 300 | First verified published workflow in Northeast/West Coast; URL, proof versus awareness excerpt. |
| 25 JBL | 570 / 280 | Retained Soundgear Clips order in CA/FL; match approved clip and stock. |
| 26 Bose | 690 / 340 | Kept Coastal Collection order in NY/MA; dated contribution, returns and stock. |
| 27 Hershey’s | 620 / 310 | Retained featured Creme Bar basket in Northeast/Midwest; substitutions, flavor and retailer timing. |
| 28 LinkedIn | 510 / 250 | First verified sandbox publish per eligible TX/NY organization; exact cohort and signed option window. |
| 29 Cursor | 660 / 330 | First submitted passing agent-change review in Northeast/West Coast; served result and shared caps. |
| 30 GitHub | 530 / 260 | First verified assigned workflow after attributed install in Northeast/West Coast; correct practice org, clip and test residual. |

[Full campaign business reference](08_campaign_analysis.md#campaign-profiles-and-business-rules)

## Scored decision patterns

These 14 positive-count scored buckets are exclusive under the Phase 08 classification. Capabilities can overlap. A sample-only explicit market-split bucket and the broader Phase 05 allocation groupings count different things.

| Pattern | Cases | Required capability |
| --- | ---: | --- |
| Scoped rollout and guardrail | 126 | Candidate metrics, eligibility and headroom |
| Observed comparison and rollout | 61 | Arm analysis and admissible treatment |
| Benchmark comparability | 57 | Named reference and comparable cohort |
| Creative placement gate | 55 | Semantic or visual clearance and factual citation |
| Rollout and unpriced test | 49 | Supported spend and controlled test design |
| Funnel or deck reconciliation | 46 | Exact-stage delivery and measurement explanation |
| Minimum confirmed evidence | 40 | Explicit evidence threshold and pending state |
| Shared cap and draft test | 18 | Dated aggregate ceiling and separate experiment |
| Rollout then priced test | 18 | Residual, price, enrollment and timing |
| Full-budget exclusive net-value reservation | 10 | Dated net economics and positive feasible alternative |
| Indivisible signed count booking | 10 | Whole price and explicit projected units |
| One block with dated per-ad value | 6 | Source-specific contribution and credit treatment |
| Fixed options with overlapping bundle | 2 | Disjoint options, pooled and local constraints |
| Worst-case authorization | 2 | Bounded unresolved counts under fixed denominator |

Do arithmetic and provenance deterministically for every case. Use semantic reasoning for signed terms, measurement definitions, comparisons, context and approved actions. Use multimodal evidence when the actual artwork or played window matters. The Phase 08 routing estimates are 110 predominantly deterministic, 334 with additional semantic review, and 56 with semantic plus targeted media review. These counts estimate workload. [Pattern and capability evidence](08_campaign_analysis.md#complexity-responsibilities-and-coverage)

## Creative cache and admissible reuse

Join through case-owned delivery to exact catalog variant. Keep ordered assets, CTA, copy, audience language, original-video window and dated clearance separately. Determine what viewers actually saw before interpreting design labels. Cache intrinsic metadata or observations by content hash, extraction settings, exact crop/offset and tool/model version. Cache case packets independently by release version, specific case and cutoff, selected reports and horizon/limit IDs. Preserve all 221 ad identities across 88 paths and 84 unique asset hashes. Dated delivery anchors use of the undated catalog. Peer content stays contextual. [Creative coverage and source limitations](06_creative_analysis.md)

General formulas, checked SQL patterns, schema knowledge and factual hash-pinned intrinsic media observations can inform production. Rebuild narrowed evidence from original release inputs with runtime cutoffs, including any local asset cache. Keep the worked expected values, pair fixtures, case-specific conclusions and all-cases/future observations outside runtime prompts and decision logic. The submission guide excludes supplied data and caches from the code archive. The full Phase 10 JSON is a development reference with links to validation artifacts. [Submission staging rules](../../SUBMISSION.md#code-zip)

## Output contract and provenance

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

Use UTF-8/LF and compact single-line arrays of JSON objects; an empty array is `[]`. Include exactly one scored row per request. Each allocation has string ad ID, scope object with string scope ID, and numeric USD. Each metric record has the same identity, plus primary and secondary metric objects with string name, unit, status and numeric/null value. Secondary adds the operator, numeric limit and boolean/null `meets_limit`. Include relevant raw counts, projected results or uncertainty bounds when requested.

A creative object supplies ad ID or null for a new concept, `element` and `proposed_change`. Add `reference` and a source citation for decision-relevant exact artwork, copy or timestamp. Comparisons use string arrays for arms, varied and held-fixed fields. Use `analyzed` with the recorded comparison ID and finding, or `proposed` with null ID and a decision rule. Include both arms' metrics and pending results where appropriate. Priced proposals require `estimated_cost_usd`, `available_for_test_usd` and `fits_budget`; add `fits_deadline` when a result deadline is supplied. Each evidence entry gives `source_id` and `detail`. Rationale should explain the actual reasons the choices clear or fail, support material facts with dated IDs, and answer any specific numeric counterfactual or creative question. [Published field guide](../../dataset/output_json.md) · [Worked formatting observations](07_worked_examples.md#output-contract-and-observed-shape)

## Validation, contradictions and open issues

Use [VALIDATION_SPEC.md](../../docs/VALIDATION_SPEC.md) and the [Phase 09 fixtures](09_edge_cases.md). The 21 failure modes cover all 75 Phase 03 findings, with 218 executed assertions and fresh evidence comparison for all 225 scored pairs. The remaining 50 scored cases receive independent checks. Pair contrasts and workload categories establish coverage of known behaviors. They do not give hidden labels or validate an eventual model.

- **Closed by release evidence.** All seven Fanout ads are attachment-free, and the ten media-only slugs belong to peer contexts. All registered paths resolve. The release size, differing fan-out totals, Phase 05 versus Phase 08 counts, and sample ordering/rounding differences reflect different scopes or conventions as described above.
- **Open organizer-side contract.** The released problem, README, template, and worked CSV agree on the header above. The Phase 00 live overview named `allocation_plan_json`, `metrics_json`, `creative_changes_json` and `comparison_json` in place of four released names. The local evidence resolves what to implement against; actual hosted acceptance and challenge-specific numerical grades remain unknown. [Original discrepancy](00_pre_analysis_validation.md#open-issues-and-working-assumptions)
- **Open business semantics.** Generic capacity units, unstated rollout/expiry horizons, contradictory same-priority terms, compatible cohort and causal attribution in ambiguous comparisons, universal projections, precision, tie-break, spend targets and generic portfolio constraints require case evidence or a stated assumption.
- **Open media and runtime.** Spoken content, unreadable details, destination or served windows without evidence, and small segment-duration overrun causes are unresolved. Provider, rate limits, credentials, costs, security behavior and evaluated production outcomes remain to be measured. Manual image and video observations are hash-pinned empirical inputs. Tool regeneration reproduces their encoding and anchors and cannot repeat the human interpretation.

## Reproduce and verify

All nine Phase 01–09 JSON generators ran in a scratch checkout against the same release and reproduced their prior files byte-for-byte. Phase 00 is a report and has no JSON generator. The media generator uses FFmpeg/FFprobe and reuses hash-pinned observations. The consolidated generator verifies 131 hashes, the released headers and cross-artifact totals. It never writes to the dataset.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild
```

**Overall dataset-analysis readiness: PASS.** Implementation can proceed against the documented local contract and reproducible evidence. Hosted validation and scored performance remain separate release gates.
