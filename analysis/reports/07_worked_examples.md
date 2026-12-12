# Phase 07 · Worked examples and expected output

The independent replay reproduced **all 59 funded ad/scope/amount combinations, all 270 metric rows, and all 37 unallocated balances**. The only allocation-array ordering difference is `case_01`. The worked file presents Boston first and the cost-ranked replay presents Seattle first. Both fund the same placements and amounts. All **752** worked citations resolve and pass the case-context and cutoff screen.

The [regression fixtures](../outputs/worked_examples.json) preserve the original CSV cells, parsed expected output, independently reconstructed candidates and allocations, exact report and limit IDs, and calculated metric primitives for every case. The [audit script](../scripts/worked_examples.py) reads the SQLite inputs through read-only connections. It revisits [Phase 00 validation](00_pre_analysis_validation.md), [Phase 01 inventory](01_dataset_inventory.md), [Phase 02 schema](02_database_schema.md), [Phase 03 quality](03_data_quality.md), [Phase 04 relationships](04_data_relationships.md), [Phase 05 formulas](05_business_metrics.md), and [Phase 06 creative evidence](06_creative_analysis.md).

## Output contract and observed shape

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

The [README](../../README.md#output), [problem statement](../../problem_statement.md#required-output), [submission template](../../dataset/output.csv), and [worked sample header](../../dataset/sample_output.csv) agree. The scored output requires one record per scored case. The worked file has 37 data rows. The release uses UTF-8 and LF without a BOM, and all 185 JSON cells in the worked file contain compact, single-line arrays. Standard CSV quoting protects commas and JSON quotation marks. The CSV balance is a decimal USD field. The two text scalar fields are case identifier and a brief rationale. The final CSV is generated through the solution API. [Submission guide](../../SUBMISSION.md#output-csv)

| JSON path | Published shape and types | Observed or conditional details |
| --- | --- | --- |
| `allocations_json[]` | `ad_variant_id` string, `scope` object with string `scope_id`, numeric `allocation_usd` | 59 objects with these fields. Two plans have `[]`. Values happen to be integer dollars in this sample. |
| `decision_metrics_json[]` | `ad_variant_id`, `scope`, `primary`, `secondary` | All 270 contain these fields. 266 add numeric `spend_usd` and integer `qualifying_outcomes`. Those are useful audit primitives. |
| `primary` and `secondary` | Both carry string `name`, `unit`, `status`, and `value` as JSON number or null. Secondary also carries string `operator`, numeric `limit`, and boolean-or-null `meets_limit`. | Four secondary objects add integer `numerator` and `denominator`. Worked primary units are `USD` and `count`. All worked secondary units are `percent`, and the operators are `<=` and `>=`. |
| Metric `status` | The guide defines `confirmed`, `pending`, `unavailable`, `partial_window`, and `projected`. | All 270 primary statuses are confirmed. Secondary has 206 confirmed and 64 pending. Guardrail verdicts are 110 true, 96 false, and 64 null. Preserve null for pending or undefined results and numeric zero for a measured zero. |
| `creative_recommendations_json[]` | String or null `ad_variant_id`, string `element`, and string `proposed_change`. Supply `reference` and an evidence citation when a specific frame, image detail, or line matters. | Seven recommendations in seven plans. All have ad IDs. Five provide string `reference`; four add string `reason` and `source_id`. A new creative may use a null ad ID. |
| `comparisons_json[]` | String `status`; `comparison_id` string for `analyzed` and null for `proposed`; string arrays `arms`, `varied`, `held_fixed`. Supply string `finding` for an analyzed comparison and string `decision_rule` for a proposal. | Two analyzed and seven proposed objects across seven plans. The two priced tests add numeric `estimated_cost_usd` and `available_for_test_usd`, plus boolean `fits_budget`. The guide conditions `fits_deadline` on a stated result deadline. No worked example contains it. |
| `evidence_refs_json[]` | String `source_id` and concise string `detail` documenting the supported claim. | All 752 references have both; 8–27 per worked plan. Counts and exact ID choices vary with the claim. |

The published requirements govern shape and conditional fields. Optional worked fields, JSON key order, two-place display rounding, and array order where the request has no ordering condition are observed conventions. Sample absence does not remove the published requirement to include forecasts, uncertainty bounds, or test feasibility when requested. The extract lists observed types, field presence and counts at every path, including list element types. [JSON field guide](../../dataset/output_json.md)

**Open contract discrepancy.** The live overview previously checked in Phase 00 supplied `allocation_plan_json`, `metrics_json`, `creative_changes_json`, and `comparison_json` in place of four published columns. This phase confirms the original local documents and release CSVs still agree on the header above. Hosted validator behavior remains unverified. [Phase 00 findings](00_pre_analysis_validation.md#open-issues-and-working-assumptions)

## Independent allocation and metric reconstruction

The replay uses request inputs and cutoff-visible records only for candidate selection. It locates exact scope/ad deliveries, separately selects qualifying outcome and secondary snapshots, retains pending states, and excludes ineligible pairs, zero spend room, and failed or unresolved guardrails. A test-only ranking then orders clearing candidates by observed cost, qualifying counts, or observed contribution per media dollar, depending on the sample objective. It assigns each candidate the smallest remaining bound among request budget, scope headroom and its applicable ad cap. The published output is read only to compare after calculation. A positive capacity field is retained as evidence, with its unit applicability still case-dependent. This replay explains the supplied outcomes; it is an empirical fit to the sample cases and has not been shown to handle scored-case contracts with different decision structures.

| Worked regime | Cases | Rollout USD | Unallocated USD |
| --- | ---: | ---: | ---: |
| Full budget spent | 10 | 1,324 | 0 |
| Partial rollout | 25 | 3,083 | 1,220 |
| Zero rollout | 2 | 0 | 200 |
| **Total** | **37** | **4,407** | **1,420** |

The two zero-spend cases differ. `case_13` holds a positive $200 budget because current results cannot support funding. `case_34` has $0 available from the start and requests a creative test. The exact replay agrees on all 59 funded triples and the 37 balances. For `case_01`, order alone differs. All metric labels, values, statuses, limits, units and supplied primitives reproduce with the cutoff join and half-even hundredth display. Half-up would change ten displayed values. [Phase 05 formula analysis](05_business_metrics.md#mixed-objectives-availability-and-worked-checks)

Ranking all candidates by their primary score within the same funded scope, before testing guardrails or caps, selects a different leader for **43 of 59 allocation rows across 30 cases**. Many differences reflect failed limits, but `case_19` has a cheaper pending alternative and `case_35` has a cheaper route at zero cap. This diagnostic includes later placements within an already funded scope, such as the fallback after a binding ad cap. Even after exclusions, objective choice matters. In `case_12`, absolute historical net value would book Northeast $89 and Midwest $36, while the request's efficiency basis books Midwest $75 and Northeast $50. In `case_27`, the ranking choice does not change the funded amounts.

## Individual case analysis

Amounts below are the independently reconstructed rollout amounts. Delivery IDs, payable bounds, raw metric values, cited and uncited candidate evidence, and published rationale are in the corresponding fixture.

| Case | Reproduced bookings and cash left | Decision evidence and requested explanation |
| --- | --- | --- |
| `case_01` | Boston `ad_12` $55, Seattle `ad_13` $110. $15 left. | Boston's cheaper video fails at 3/25, while text passes at 1/25 and takes its $55 ad cap. Seattle text is pending; video clears. Separate the completed Boston result from the proposed Seattle opener. |
| `case_02` | NYC `ad_05` $77, Chicago `ad_04` $77. $17 left. | Chicago's 30-request delivery maps to an ineligible audience. The booked Chicago record has 19 and 5% rejects within the 8% cap. Scope ID distinguishes the audiences. |
| `case_03` | Chicago `ad_06` $73. $112 left. | Chicago's count leader `ad_08` has 4/23 late. The 6% cap allows one late order for that cohort. `ad_06` clears at 1/24; Twin Cities has cap $0. |
| `case_04` | Seattle `ad_16` $81. $84 left. | Seattle's $3.37 cheaper candidate fails the uninstall limit. Pending `ad_15` would still cost $5.85 versus $3.94 even if it cleared. Boston is closed. |
| `case_05` | West Midlands `ad_21` $87, Greater London `ad_23` $74. $21 left. | Rank confirmed gift claims, not poster scans. The selected rates per $100 historical spend are 41.51 and 28.57. Both hit their market caps. |
| `case_06` | US `ad_27` $74, Canada `ad_27` $86. $0 left. | Market guardrails clear separately. Pool $105 and 37 actual confirmed downloads for $2.84 per download. Form submissions do not count as downloaded guides. |
| `case_07` | Dallas–Fort Worth `ad_31` $65, Houston `ad_28` $78. $57 left. | Credit distinct four-line households completing transfers. Each market clears; the funded cohorts total 26 households and 2/28 transfer failures. |
| `case_08` | Mumbai `ad_36` $82. $49 left. | Mumbai's 1/16 returns pass 9%; a second return would yield 12.50%. Delhi NCR has zero spend room. Missing catalog copy does not erase the confirmed paid orders. |
| `case_09` | California `ad_38` $98, New York `ad_40` $66. $36 left. | Local winners cost $3.28 and $4.29. The caption emphasis differs, so the evidence does not support reusing one message in both markets. |
| `case_10` | California `ad_41` $103, Texas `ad_41` $74. $0 left. | Each market's return rate clears. California reaches its cap and Texas retains $3 of placement headroom despite $0 remaining at request level. |
| `case_11` | Northeast `ad_47` $78, West Coast `ad_48` $66. $56 left. | Northeast volume leader `ad_48` has 20/25 = 80%, 12 percentage points below the 92% lower bound. It can still win in another market with separate clearing evidence. |
| `case_12` | Midwest `ad_53` $75, Northeast `ad_53` $50. $0 left. | Midwest's $329/$61 = 5.39 net per media dollar outranks Northeast's $343/$73 = 4.70. Higher absolute contribution would put Northeast first. |
| `case_13` | No spend. $200 left. | Northeast's numeric candidates fail while pending `ad_56` can be reassessed for ≤15% when its Jan 20 count is published. The West Coast Jan 23 settlement comes after the Jan 22 decision deadline. |
| `case_14` | Pacific `ad_59` $69, Eastern `ad_60` $88. $3 left. | Pacific's 20-publish volume leader has only 80% success against an 89% floor. The chosen prompts have 17/18 and 16/17. |
| `case_15` | Area B `ad_63` $70. $101 left. | The 30-outcome archive is an ineligible scope even though it shares the Area B label. Area A is separately blocked by a zero spend cap. |
| `case_16` | London `ad_69` $30, West Midlands `ad_70` $89, London `ad_70` $45. $36 left. | The $30 ad cap is inside the $75 London scope cap. The second London variant uses the remaining $45 after the intervening West Midlands booking. |
| `case_17` | Parbhani `ad_73` $69, Nashik `ad_71` $59. $0 left. | The Panchvati-specific caption has a zero Parbhani ad cap. Generic `ad_73` clears there at 1/19 rejections. Both bookings use receipt-verified purchases. |
| `case_18` | West Midlands `ad_76` $78, Greater London `ad_75` $68. $54 left. | The reviewed no-show complements are 13/14 and 12/13 attendance. Check this is the eligible E-Tech cohort rather than all bookings. |
| `case_19` | Atlanta `ad_82` $81. $101 left. | Atlanta `ad_84` would be cheaper ($3.18 vs $3.45) if the Jul 8 substitution report clears. It is pending today and Chicago has no slots. |
| `case_20` | Hyderabad `ad_87` $94, Pune `ad_87` $74. $23 left. | Funnel audit shows 20/37 = 54.05% and 18/52 = 34.62% of starts delivered. Base the bookings and guardrail checks on eligible deliveries by scope. |
| `case_21` | California `ad_92` $99, New York `ad_94` $55. $0 left. | Retained-order rates 5.88% and 5.56% imply cushions of 4.12 and 4.44 percentage points. The remaining budget truncates the second buy. |
| `case_22` | Texas `ad_99` $78, Colorado `ad_100` $78. $44 left. | Texas install leader `ad_98` has 51 installs but only ten fulfilled outcomes for $54. Colorado install leader `ad_97` has 48 and a pending uninstall review. |
| `case_23` | Orange County `ad_103` $77. $60 left. | Volume leader `ad_102` has 6/31 cancellations. The funded option clears with 1/22, and Los Angeles has no pickup slots. |
| `case_24` | US Eastern `ad_107` $84, US Pacific `ad_108` $93. $0 left. | 0/30 is a measured zero for the Eastern option. A blank misroute numerator for another creative cannot clear the guardrail. Count test-mode checkouts. |
| `case_25` | West Coast `ad_113` $65. $106 left. | 47/50 equals the 94% lower bound and passes. One fewer favorable event yields 92% and fails. |
| `case_26` | Florida `ad_120` $25, California `ad_120` $87, Florida `ad_117` $50. $0 left. | Florida cap applies only to that ad/scope pair. Both Florida ads charge the same $105 scope cap, and the remaining budget determines the $50 fallback. |
| `case_27` | New York `ad_124` $84, Massachusetts `ad_123` $86. $27 left. | Selected historical net amounts are $620 and $536. Reversing one credited order subtracts $42 in each separate cohort. |
| `case_28` | Northeast `ad_127` $76, Midwest `ad_128` $78. $23 left. | Each clears at 1/21 substitutions. At fixed denominator a second substitution moves either to 9.52%, above 9%. |
| `case_29` | Texas `ad_132` $96. $49 left. | Mexico City's 27 verified publishes belong to excluded inventory and New York has cap $0. Texas clears at 15/16. |
| `case_30` | West Coast `ad_135` $71, Northeast `ad_137` $81. $36 left. | Filter by settled failure rate at market level. Proposed first-line timing cue should leave audience and spend fixed and improve qualifying review cost under the 16% limit. |
| `case_31` | Northeast `ad_139` $79, West Coast `ad_139` $72. $0 left. | Verified workflow cost is $3.06 versus $3.75. The West Coast scope cap leaves $7 of headroom even though the request balance is exhausted. |
| `case_32` | Los Angeles `ad_102` $40. $0 left. | Equal $36 arms yield 18 vs 12 pickups and 2% vs 3% cancellations. The 50% volume lift is for the tested still with both flavor and composition changed. Test cup count with the flavor fixed. |
| `case_33` | Hyderabad client `ad_85` $50. $0 left. | Meesho copy suggests a delivery-message test, but different flight and bundled discount prevent a clean benchmark. Use only the clearing client placement for funding. |
| `case_34` | No rollout, initial budget $0. | `video-segment_473` gives 5.28 CTA clicks/100 starts versus 0.71 in `video-segment_443`. Test the selector at 4.0–7.8 s against later qualifying outcomes. |
| `case_35` | West Midlands `ad_76` $50. $20 left. | `ad_75` is cheaper ($3 vs $5) but has a signed $0 cap. The remaining $20 can only be reconsidered if that eligible route reopens. |
| `case_636` | Northeast `ad_139` $90. $60 left. | `ad_139` clears at 5%; cheaper `ad_142` fails at 8.33%. Separate $50 test has $10 headroom after the signed rollout. |
| `case_637` | Northeast `ad_139` $120. $30 left. | Same eligible copy, different cap. Separate $50 test is $20 short, and the available balance would buy $15 per arm. |

## Citations, rationale and creative evidence

All funded placements have citations to the selected outcome and secondary reports. The sample has standalone delivery citations for 57 of 59 funded rows and standalone scope citations for 58. Both omissions in the delivery count are in `case_01`, which traces those placements through report IDs and the analyzed comparison. All six applicable ad limits for funded rows are cited. The complete citation set spans 270 secondary reports, 269 outcomes, 78 deliveries, 67 scopes, 37 request refs, 15 ads, ten limits, four segments and two comparisons. These counts describe sample practice. Cite each material claim through sufficient source IDs, with a short detail binding report to claim.

The observed rationale runs 22–43 words. A robust explanation connects the requested qualifying event and dated evidence to the funded choice, names the blocking reason for a credible alternative, reconciles the budget and relevant caps, and answers each requested counterfactual, timing, or creative question with its numerical result. A short rationale can refer to a structured metric or comparison when that meaning is clear. Where the requested calculation appears only implicitly in the sample, carry through the explicit result. Examples include the one-late-order allowance in `case_03`, the 12 percentage-point shortfall in `case_11`, the two market install leaders in `case_22`, and $15 per arm in `case_637`.

The two analyzed comparisons use genuine comparison and arm IDs. Both worked findings match the scoped outcome and guardrail arithmetic. The seven proposed tests have null comparison IDs and their own decision rules, with varied and held-fixed fields. The two priced proposals keep $50 outside rollout accounting and report feasibility against the residual. The seven creative recommendations range from a caption edit to a timestamped opener and a still recomposition. For a creative claim, cite its ad, exact served media or frame when material, and a scoped qualifying criterion for the later test. Peer creative in `case_33) supports a hypothesis; matched client records support the spending.

## Regression fixture policies and coverage gaps

Use the fixture's raw CSV cells for serialization drift, its parsed values for semantic comparisons, and its independently reconstructed evidence for calculation checks. Compare scope/ad/amount triples independently of array order unless the request specifies sequence. Preserve order where a case asks for one, such as the shared-cap sequence in `case_16`. Test cutoff exclusion, null versus measured zero, ratio precision, budget and constraints, and claim-level evidence separately. Rationale text is a golden reference for relevant assertions rather than an exact match string. The fixtures live under ignored analytical outputs and do not belong in production prompts or the submission.

| Scored scenario with zero sample instances | Scored cases or categories |
| --- | ---: |
| Overlapping fixed booking options and bundle | 2 |
| Full-budget exclusive net-value reservations | 10 |
| Indivisible signed count bookings | 10 |
| Dated request per-ad unit terms in one-block scenarios | 6 |
| Net-value cases with blank structured values | 16 |
| Integer projection or explicit minimum confirmed evidence before funding | 60 |
| Multiple deliveries in one comparison arm | 14 |
| Identical master content with different reported playback windows | 12 |
| Explicit crop approval or locked original artwork | 2 |
| Priced test with an explicit January 31 or February 25 result date | 4 |
| Visible but future-effective limit versions | 68 |
| Earlier higher outcome counts replaced by downward revisions | 75 |
| Scored secondary labels or label/operator pairs absent in sample | 23 |

Counts overlap. The JSON lists case IDs and additional gaps such as comparison assignment overlap and competing secondary labels. The worked sample demonstrates the general eligibility, cap, and settled-data behaviors but leaves these richer contracts without golden output rows. The dedicated Phase 03–06 analyses supply release-backed regression scenarios for those conditions. Hosted validation, the causal sufficiency of many comparisons, and the applicability of an objective-ranked fill rule outside the worked cases remain unresolved.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/worked_examples.py
```

The generator writes the ignored JSON with fixture version 1. Exact inputs and worked cells are preserved. The replay's Decimal results use strings in the analytical artifact so a test can compare exact currency values without losing precision.
