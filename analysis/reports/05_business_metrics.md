# Phase 05 · Business metrics and calculations

The release has **three structured objectives, 30 qualifying event labels, and 53 requested secondary metrics** across 537 requests. The audit reproduced all **270 structured metric rows** and reconciled all 37 worked plans. Ten displayed values distinguish half-even from half-up at exact hundredth ties. Case-specific rules also matter. Two Starbucks requests use the same projected bookings but produce different feasibility results because one adds a per-market guardrail.

The [machine-readable audit](../outputs/business_metrics.json) contains the complete case taxonomy, campaign outcome definitions, every metric label and operator, sourced numerical examples for 18 formulas, all 54 net-value case audits, and raw versus displayed worked calculations. The [reproduction script](../scripts/business_metrics.py) uses cutoff-filtered SQL from [Phase 04](04_data_relationships.md) and Decimal arithmetic for the calculations. It builds on [Phase 00](00_pre_analysis_validation.md), [Phase 01](01_dataset_inventory.md), [Phase 02](02_database_schema.md), and [Phase 03](03_data_quality.md).

## Objective and allocation taxonomy

| Structured objective | Scored | Sample | Total | Primary unit |
| --- | ---: | ---: | ---: | --- |
| `cost_per_outcome` | 418 | 34 | 452 | USD per qualifying event, serialized as `USD` in worked rows |
| `max_confirmed_outcomes` | 30 | 1 | 31 | Count of qualifying events or units |
| `net_value` | 52 | 2 | 54 | USD contribution after applicable costs |
| **Total** | **500** | **37** | **537** | |

The 30 briefs give 27 cost-oriented campaign descriptors, two net contribution descriptors (Barnes & Noble and Bose), and one net fulfilled unit descriptor (Target). Case objectives can differ from the brief's usual objective. The brief defines the credited business event, and the case specifies the requested decision. The extract carries all 30 verbatim primary descriptions and qualifying definitions and maps them to the request event labels. For example, AT&T credits four distinct active lines with required ports complete, Target counts eligible units after cancellation and return deductions, and Fanout credits one workspace after both channels publish.

The 53 requested secondary labels all have report evidence for at least part of the applicable case inventory. The source has 61 secondary labels. Eight appear only as other evidence, including `return_rate`, `demo_error_rate`, and `test_drive_no_show_rate`. Exact labels control the calculation. Some guardrails measure favorable outcomes, shares, or success rates with lower bounds. There are **490 scored and 33 sample `<=`** requests, and **10 scored and four sample `>=`** requests. Rates and thresholds use percentage points on the 0–100 scale. For example, 3/25 is 12%, which exceeds a 10% upper limit. The JSON lists the 53 labels by subset and operator and preserves each raw threshold. [Problem statement](../../problem_statement.md#what-you-need-to-build) · [Output field guide](../../dataset/output_json.md)

| Allocation wording priority | Scored | Sample | Treatment |
| --- | ---: | ---: | --- |
| Fixed options with overlapping bundle | 2 | 0 | Keep signed projections, market caps, and exclusivity. Check the exact rollout and market guardrail instructions. |
| Full-budget exclusive net-value reservations | 10 | 0 | Price each entire signed alternative, project whole outcomes, and require positive value and the historical guardrail. |
| One indivisible signed outcome booking | 10 | 0 | Evaluate whole bookings at the visible signed price. |
| One further block with dated per-ad value terms | 6 | 0 | Read the supplied dated unit terms and preserve the one-block context. These requests do not specify the same whole-outcome rounding instruction. |
| Rollout before priced test | 18 | 2 | Reconcile rollout first. Price and time the proposed test independently. |
| Explicit market split or multi-market booking wording | 50 | 5 | Respect each scoped cap and criterion. Pool only where the request and evidence support combining. |
| Zero rollout budget | 0 | 1 | Assess evidence and a future test with zero rollout spend. |
| General evidence and cap analysis | 404 | 29 | Case-specific evidence, creative, and eligibility conditions still apply. This residual group does not declare spend divisible or require the budget to be exhausted. |

The grouping uses ordered wording rules over all 537 requests, with **100 joint combinations** of allocation group, objective, event, secondary label, and operator. Nonexclusive flags remain separate. For instance, 40 requests expressly set a minimum number of confirmed outcomes before an unproven option can be funded, and 57 reference a delivery by ID. The JSON stores the case IDs, request text, and flags so that a wording classification can be checked against the source.

## Formula reference

Let `S` be historical media spend in USD, `Q` settled qualifying outcomes, `N` secondary events, `D` the reviewed denominator, `L` the limit in percentage points, and `x` planned media spend. Unit contribution is `v`, and a separately applicable incentive is `c`. Each ID has a source and a numerical example in the [formula reference](../outputs/business_metrics.json). Counts represent the qualifying unit defined by each case.

| ID | Formula and unit | Source and verification | Reproducible example |
| --- | --- | --- | --- |
| F01 | Cost per outcome `S/Q` for `Q > 0`, USD per outcome | Briefs and worked evidence | `case_01` Boston video cost $72 for 12 orders, or $6 each. |
| F02 | Sum qualifying counts across compatible disjoint deliveries | Documented and verified | `case_07` has 13 Dallas–Fort Worth plus 13 Houston households, for 26. |
| F03 | Secondary rate `100 × N / D` for positive `D`. Compare `100 × N` with `L × D` under the stated inclusive operator | Documented and verified | `case_01` Boston video has 12% and fails the 10% upper limit. Boston text has 4% and passes. |
| F04 | Pooled cost `sum(S_i) / sum(Q_i)` and pooled rate `100 × sum(N_i) / sum(D_i)` | Verified arithmetic with case-specific pooling | `case_07` has $139/26 ≈ $5.35 and 2/28 ≈ 7.14%. |
| F05 | Historical net contribution `Q × (v − c) − S`, USD | Verified in cases 12 and 27. Incentive must apply separately. | `case_27` New York gives `16 × 42 − 52 = 620 USD`. |
| F06 | Net contribution per media dollar `V/S` for positive `S`. One reversal changes `V` by `−(v − c)` at fixed spend | Verified case-specific readings | `case_12` Midwest gives $329/$61 ≈ $5.39 per dollar. A reversal in `case_27` lowers $620 to $578. |
| F07 | Whole outcome projection `floor(x × Q / S)` for the signed indivisible contracts | Explicit in 20 requests | `case_54/ad_41` gives `floor(150 × 108 / 1453.08) = 11`. |
| F08 | Projected booking net `floor(x × Q / S) × (v − c) − x`, USD | Explicit full-budget finance contract and verified signed terms | `case_59/ad_101` gives `21 × (9.20 − 0.55) − 135 = 46.65 USD`. |
| F09 | Unallocated budget `U = B − sum(x_i)`. Keep scope and scope/ad spend within applicable caps | Documented and verified | `case_01` leaves $15 from $180 − $55 − $110. London ads in `case_16` use $30+$45 of the shared $75 cap. |
| F10 | For `<=`, max integer `N = floor(L × D / 100)`. For `>=`, min `N = ceil(L × D / 100)` | Request and exact percentage arithmetic | `case_03` Chicago has 23 reviews and a 6% limit, allowing one late order. A 90% floor on 23 reviews would require 21 successes. |
| F11 | Test price `T = sum(arm prices) + fee`, fit `T <= U`, and equal-arm affordability `(U − fee) / k` for nonnegative residual | Documented and verified | `case_636/637` need $50, with $10 headroom or a $20 shortfall. In `case_637`, $30 buys $15 per arm. |
| F12 | Parallel delivery takes `max(ceil(required_i / daily_i))` days. Add delivery and review days to start and verify unique inventory | Dated IKEA and Postman quotes | `case_50` has `ceil(15/18) = 1` delivery day and two days of review. Jan 28 + 1 + 2 gives Jan 31. |
| F13 | Projected mixed guardrail `100 × sum(projected events) / sum(projected denominators)` with any separately stated local tests | Signed projections in cases 293/442 | Both standalone buys produce 4/40 = 10%. Seattle contributes 3/20 = 15%. |
| F14 | Conditional linear transfer `projected Q_i = x_i × Q_i / S_i` and `projected D_i = x_i × D_i / S_i`. Keep projected outcomes within capacity if units match. | Candidate model with explicit response and unit assumptions | $50 against historical $100 with 12 outcomes and 24 reviews projects six outcomes and 12 reviews. Capacity five fails if expressed in those outcomes. |
| F15 | Display to hundredths with decimal half-even for this audit and compare unrounded quantities | Reproduces all structured worked values. The contract leaves universal precision unspecified. | `case_02` has 82/16 = 5.125, displayed as 5.12. Half-up gives 5.13. |
| F16 | Relative count lift `100 × (Q_treatment / Q_control − 1)` with positive control counts and comparable exposure | Verified equal-spend worked comparison | `case_32` gives 50% lift from 18 versus 12 fulfilled pickups for the whole tested still. |
| F17 | Segment CTA clicks per 100 starts `100 × clicks / starts`; delivery CTR `100 × clicks / impressions` | Worked segment measure verified; CTR is descriptive | `case_34` gives 29/549 × 100 = 5.28 versus 7/980 × 100 = 0.71. `delivery_01` has CTR 2.625%. |
| F18 | For an express unproven-option floor, require `settled Q >= minimum` before funding | Documented request rule | `case_81` sets 10. Nine fails the evidence floor, and ten satisfies it. |

Pool underlying amounts and counts only when the label, window, deduplication, assignment, and interpretation agree. Pooled cost weights per-delivery cost by qualifying outcomes. The secondary rate weights the rates by reviewed denominators. A funded placement's projected denominator may differ from its projected qualifying outcomes, and a weighted average by budget only matches the correct projected rate under additional exposure assumptions. If compatible additive exposure is supported, forecast the event count and its denominator separately, with their ratio conditional on an unchanged mix and measurement window. Use the signed projected counts where supplied. Historical CTA/CTR and early funnel outcomes can inform creative choices; final funding follows the request's qualifying evidence. [Published comparison guidance](../../problem_statement.md#when-to-use-an-ab-comparison)

## Budget, capacity, and proposed tests

The request budget is the available decision budget. The brief's total and test allowance describe a different budget horizon. The release supplies no campaign-wide ledger proving how much of a testing allowance remains. Avoid subtracting historical spend from the request balance or treating the whole brief allowance as available cash. Apply any explicit testing ceiling and confirmed prior commitments. Keep approved scope and ad constraints separate. Case 26 illustrates an ad cap of $25 in Florida without transferring that cap to California, and two Florida ads sharing the $105 state limit. [Submission output contract](../../problem_statement.md#required-output) · [Phase 04 limits](04_data_relationships.md#versions-and-limit-horizon)

There are 18 populated `remaining_capacity` records. Seventeen are local zero-cap rows with $0 spend caps. `ad-limit_01` records capacity 12 and $55 spend for Boston text in `case_01`. The table leaves the capacity unit unspecified. Use the request and dated operational terms to establish an outcome or inventory unit before converting capacity to a media ceiling. Negative headroom means there is no feasible additional purchase under that constraint. No source repair is implied.

The audit records 20 priced-test examples or price components. For the cases with explicit schedules, it checks media plus fee, minimum participants per arm, approved unique recipients, delivery days, and reporting days separately.

| Case and cutoff-visible quote | Rollout-at-caps balance or worked balance | Arithmetic and result |
| --- | ---: | --- |
| `case_50 / ad-limit_10` | $51 | $22+$22+$6=$50. One delivery day, two review days, and 34 approved per arm for a 15-person minimum. Jan 31 readout fits. |
| `case_88 / ad-limit_13` | $17 | Same $50 and Jan 31 schedule. The balance is $33 short. |
| `case_433 / ad-limit_698` | $30 | $28 standard has 24 needed at 12/day and reads out Feb 26. $22 accelerated has 17 approved for a 16-person minimum, delivers in one day, and reads out Feb 25. |
| `case_459 / ad-limit_701` | $30 | Standard misses Feb 25. Accelerated has only 13 approved per arm against 16 needed. The provisional quote and later roster refresh do not fix this at cutoff. |
| `case_636`, `case_637` worked | $60, $30 | Two $25 arms cost $50. The first fits with $10 spare. The second is $20 short. |

Use the specific quote's day-zero convention and whether arms run in parallel. Proposed experiment costs belong in comparison feasibility. The rollout output's unallocated budget is computed from rollout allocations alone. When a creative effect is unproven or a guardrail is unresolved, a future controlled test can be appropriate even if today's supported rollout is smaller or zero.

## Net-value evidence

All **54** net-value requests have a separate economics audit. Of these, **38** supply a structured outcome value (36 scored, two sample), **six** provide dated per-ad contributions in the question, and **ten** use the approved reservation terms in `ad_limits.reason`. All 16 missing structured scored values therefore have a traceable source. The audit keeps the signed date, limit ID where applicable, historical delivery spend and exact qualifying reports, explicit incentives, and excluded later limit rows. Blank incentives remain blank in the inputs. The arithmetic subtracts an incentive only when separately supplied and applicable.

| Missing structured value family | Cases | Source and treatment |
| --- | --- | --- |
| Target, Barnes & Noble, Bose per-ad values | `case_36`, `case_44`, `case_158`, `case_296`, `case_532`, `case_569` | Dated question terms effective Jun 16 or Dec 15. First variant is $22 or $18 by case and second $25. Terms already reflect returns and offer credits. Apply the signed terms to the qualifying variant. |
| CHAGEE | `case_59`, `case_470` | Visible signed $135 full-booking terms July 23. The cases differ in unit economics and incentive. |
| Nike | `case_145`, `case_346` | Visible signed $125 terms Sept 24. Subtract $2.00 or $3.00 per projected qualifying order as requested. |
| DailyObjects | `case_245`, `case_282` | Visible signed $150 terms May 14. Subtract $0.75 or $0.65 per order. |
| Hershey’s | `case_291`, `case_518` | Visible signed $160 terms May 6. Subtract $0.65 or $0.70 per order. |
| Amazon | `case_343`, `case_626` | Visible signed $160 terms July 2. Subtract $0.80 or $1.25 per qualifying basket. |

For `case_59`, `ad-limit_737` and `ad-limit_739` give $9.20 and $6.30 before the $0.55 incentive. The whole-count projections are 21 and 28, with respective net values of **$46.65 and $26.00**, both inside the settled guardrail. The later revision `ad-limit_738` is excluded. In `case_470`, the corresponding values are **−$35.25 and −$44.00**. Both alternatives fail the request's positive-value requirement even though their historical guardrails pass. The reservation constraints require one indivisible option or no purchase. In the six request-text economics cases, the audit reports observed contribution and efficiency under the supplied unit terms. It leaves projected booking value open where no specific whole-count projection convention is supplied.

## Mixed objectives, availability, and worked checks

- **Per allocation versus mixed guardrails.** In `case_293`, the signed Seattle and Boston standalone options total $120, 20 orders, and 4 uninstalls from 40 installs. That meets the account-wide 10% cap exactly; the $100 bundle gives 17 orders and 2/30. In `case_442`, the standalone pair fails because Seattle by itself is 15%, above the extra 12% market cap. The bundle gives 1/12 and 1/18 in its markets and passes both levels. The signed scope and ad caps allow the cited costs. The bundle overlaps both standalone options and cannot be combined with them. Do not use the account-wide requirement to waive a per-market rule in other cases.
- **Evidence states.** A confirmed zero belongs in a count metric. Cost per outcome is undefined with zero qualifying outcomes, so retain spend and zero counts alongside a NULL ratio. A zero denominator produces no secondary rate or limit verdict. A report expected later is pending, a missing usable report is unavailable, and a documented incomplete window is partial. A modeled forecast is projected. Never substitute a favorable point result for missing evidence.
- **Downward revisions and compatible cohorts.** Use the exact event/guardrail label and most relevant visible measurement definition, with publication before selection. In `case_54`, `outcome-report_1654` corrects a cumulative 228 to 108, and the signed $150 block projects 11 whole outcomes. Counting both rows would change that forecast. The other $71 block projects seven. Comparison arms can sum only when assignment and event deduplication support it. [Phase 03 revision and assignment evidence](03_data_quality.md#duplicate-counting-and-measurement-definitions)
- **Funding versus tests.** Scope eligibility, per-ad clearance, relevant settled evidence, positive value where required, and feasible caps support a current purchase. A cheaper ad with a failed or pending guardrail can leave spend unused. `case_13` withholds its entire $200, `case_34` begins with a $0 rollout budget and calls for a creative test, and `case_03` purchases $73 of $185 because its other market has a zero cap.

The 270 worked rows contain 244 cost-per-outcome values, 16 net-value values, and ten outcome-count values. The secondary check found 206 confirmed and 64 pending rows. Unit, label, status, operator, limit, displayed values, pass/fail, and supplied integer primitives all match the source calculations. The 59 allocations pass the corresponding scope/ad spend-cap checks at `as_of`, and every worked balance reconciles.

Nine primary displays and one secondary display would differ under half-up. The extract keeps those alternative results visible through the raw values and flags. Under half-even there are **zero structured formula discrepancies**. A narrative cross-check also resolves the apparent Target conflict. Chicago `scope_76/ad_08` has 4/23 (`secondary-report_39`), consistent with the rationale. The 4/21 row belongs to Twin Cities `scope_115`. Geography is part of the evidence key. Case-specific narrative requests may require additional calculations beyond the structured fields, such as the maximum late-order count in Target or the two segment rates in `case_34`.

## Candidate optimization methods and open semantics

| Problem shape | Appropriate formulation | Grounding and example |
| --- | --- | --- |
| Rank eligible options by historical cost | Rank defined (S/Q) within a comparable cohort. For an actual mixed rollout minimizing `sum(spend) / sum(projected outcomes)`, impose an explicit positive denominator and any stated service target. A linear-fractional program is possible when projections are linear. | F01/F04. Boston text at $9 qualifies its guardrail; Boston video at $6 fails. Minimum-ratio alone does not imply a full-spend preference. |
| Maximize expected qualifying count with divisible purchases | Linear program if response coefficients and capacities are supported. Use the F14 assumptions only after checking the case; use integer units only where required. | F02/F14. The explicit count case `case_54` uses F07 instead and compares 11 against seven. |
| Maximize net contribution with divisible purchases | Maximize `sum(projected outcomes_i × (v_i − c_i) − spend_i)` subject to budget, eligibility, applicable caps, and guardrails with a zero-spend alternative. | F05/F08/F09. For equal spend a higher unit count can still produce less value when the retained unit contributions differ. |
| Exclusive reservation or overlapping set of bookings | Enumerate the few signed options or use 0–1 MILP with binary purchase indicators, conflicts, and fixed prices/counts. With known projected rates and a positive denominator, a rollout constraint can be expressed as `100 × sum(projected events) <= limit × sum(projected denominators)`, or the reverse for a floor. Add per-market constraints only where called for. | F03/F07/F08/F13, including the different `case_293` and `case_442` results. |
| Test slot and deadline choices | Compare a short list or use discrete scheduling with cost, per-arm enrollment, throughput, disjoint inventory, and report delay as constraints. | F11/F12. The Postman accelerated slot fits one roster and misses the other's minimum by three people per arm. |

**Unresolved semantics.** The release does not prescribe a universal response curve, denominator scaling rule, uncertainty interval, tie-breaker, full-spend target, automatic portfolio guardrail, or precision for every future output. Verified whole-count rounding is specific to the signed contracts, and the structured examples support the observed display convention. Generic modeling choices need case-specific evidence or an explicit assumption. Shared cap units, compatible exposed populations, and rollout start dates can require reading the brief, request wording, and signed dated notes together. The audit verifies calculations and examples. It deliberately leaves allocation-engine design and implementation for a later phase.

## Reproduce

```bash
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/business_metrics.py
```

The JSON includes executed SQL and returned row counts. Decimal results are stored as strings to preserve precision for comparison and reproduction. The generator writes only the ignored analytical artifact.
