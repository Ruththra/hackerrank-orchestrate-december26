# Stage 2.06 deterministic metric calculation

**Status** PASS · 13 December 2026. Stage 2.07 can begin. [Stage 2 plan](implementation_plan.md) · [Selected evidence contract](temporal_snapshot_selection.md) · [Verified formula sources](../../analysis/reports/05_business_metrics.md#formula-reference)

## Interfaces and calculation policy

```python
from agent.decision import calculate_case, calculate_cohort, present

result = calculate_case(selected_owned_evidence)
placement = next(iter(result.placements.values()))
displayed_primary = present(placement.primary.ratio or placement.primary.value)
delivery_id = selected_owned_evidence.deliveries[0].delivery.delivery_id
single = calculate_cohort(selected_owned_evidence, (delivery_id,))
```

- `calculate_case(evidence: SelectedCaseEvidence, *, financial_terms: Sequence[FinancialTerms] = ()) -> CaseMetrics` calculates each scope/ad placement and retains total historical spend once per owned delivery.
- `calculate_cohort(evidence: SelectedCaseEvidence, delivery_ids: Sequence[str], *, pooling: PoolingEvidence | None = None, observed_only: bool = False, financial_terms: Sequence[FinancialTerms] = ()) -> CohortMetrics` calculates an explicit delivery cohort. Multiple deliveries require a source reference and affirmative disjointness covering those exact IDs. A cross-market cohort also requires explicit authorization in that proof and compatible non-geographic placement dimensions. Outcome definitions and supplied windows and secondary labels and window lengths must match within their own families.
- `compare_metrics(baseline: Metric, treatment: Metric, *, comparable_exposure_ref: str) -> MetricComparison` checks metric identity, units, measurement basis, full coverage and disjoint IDs. It returns absolute difference, relative percent when baseline is positive, and percentage-point difference for percentage metrics. Its evidence reference is supplied by the caller after verifying comparable exposure.
- `divide(numerator, denominator)`, `percent(numerator, denominator)`, `sum_money(amounts)`, `sum_counts(counts)`, `contribution(outcomes, spend, terms)`, and `present(value)` provide pure numerical helpers. `reservation_terms(...)` accepts source-backed typed quote fields from a caller, retains the price, date and source text, and returns a reservation-only basis. It performs no retrieval.

The engine consumes only observed `metric_primitives` from the temporal selector. It validates selected delivery, report, and cutoff identity again at the calculation boundary. It takes counts from the exact success event at outcome stage and never substitutes a funnel count. `Coverage` retains the case and campaign, scope and ad identity, all and included delivery IDs, selected report IDs, exact included and historical spend, exclusions with reasons and any withheld selected primitives. Superseded reports cannot contribute a value. Raw source IDs and typed terms support reproducible arithmetic without copying raw evidence packets.

Full-cohort calculations with missing, pending, provisional or incompatible inputs are withheld. Explicit observed-only mode computes a partial result only after validating cohort compatibility. Spending and counts use the same included deliveries for each outcome calculation. Historical media spend still reconciles across all owned deliveries. Ineligible historical observations remain valid source observations and do not authorize additional spending. Peer packets are rejected by these owned calculation interfaces.

Use integer counts and exact Decimal monetary primitives. Individual SQLite spend amounts came through the prior cent conversion. Ratios keep their numerator and denominator and expose a 50-significant-digit Decimal approximation plus an exact Fraction. Exact arithmetic also supplies threshold headroom and a numeric integer bound. `present` uses rational half-even hundredth rounding, including exact halfway values, for comparison with released samples. A zero denominator yields no value. A zero numerator is a measured zero with a valid positive denominator. Zero spend with positive qualifying outcomes yields zero cost per outcome and undefined outcomes per dollar. Negative net contribution is valid.

## Formula coverage

`S` = scoped historical spend, `Q` = qualifying outcome count, `N/D` = secondary event and exposure counts, `L` = percentage limit, `v` = contribution per eligible outcome, `c` = separately applicable incentive, `x` = planned spend, `B` = available budget, and `V` = net contribution. Historical source formulas use named delivery and selected report primitives as shown below. Absent inputs withhold dependent calculations. All ratios require a positive denominator. Counts and money are exact, and only display uses hundredth rounding.

| ID | Status | Definition, unit, and applicability |
| --- | --- | --- |
| F01 | IMPLEMENTED | `S/Q`, USD/outcome, for exact selected qualifying counts and spend at the same delivery grain. |
| F02 | IMPLEMENTED | `sum(Q)`, qualifying units. Multiple deliveries require source-backed disjointness and compatible labels, definitions, windows, and audience/placement basis. |
| F03 | IMPLEMENTED | `100N/D`, percent, for exact selected secondary evidence. Arithmetic headroom is `L − rate` for an upper limit and `rate − L` for a lower limit. Final verdicts are deferred. |
| F04 | IMPLEMENTED | `sum(S)/sum(Q)` and `100 sum(N)/sum(D)` for separately compatible observed cohorts. Exact summed denominators and contributing report IDs are retained. |
| F05 | IMPLEMENTED | `Q(v−c)−S`, USD, for historical contribution with applicable typed economics. `Qv` is gross modeled contribution before any separately applicable incentive and media charge. |
| F06 | IMPLEMENTED | `V/S`, USD per USD, and `−(v−c)`, USD per one reversed credited outcome at fixed media spend. Uses F05 source inputs. |
| F07 | DEFERRED | `floor(xQ/S)`, whole projected outcomes where an indivisible signed booking explicitly requires it. |
| F08 | DEFERRED | `floor(xQ/S)(v−c)−x`, projected booking contribution in USD. Requires applicable booking terms and authorized price. |
| F09 | IMPLEMENTED, arithmetic | `B−sum(x)`, USD, for supplied allocations. Cap verification and placement selection are deferred. |
| F10 | IMPLEMENTED, arithmetic | `floor(LD/100)` for an upper cap, `ceil(LD/100)` for a lower floor. Returns an integer count and no verdict. |
| F11 | DEFERRED | `sum(arm prices)+fee`, USD, with cash remaining and equal-arm affordability `(U−fee)/k` where specified. |
| F12 | DEFERRED | `max(ceil(required_i/daily_i))` delivery days in parallel, plus review days, with unique inventory verification. |
| F13 | DEFERRED | `100 sum(projected events)/sum(projected denominators)`, percent, when authorized projected counts and portfolio rules are available. |
| F14 | DEFERRED | `xQ/S` and `xD/S`, projected counts under an explicitly justified response model and capacity unit. |
| F15 | IMPLEMENTED | Display half-even to hundredths directly from the exact quantity or ratio. Preserve underlying arithmetic for later checks. |
| F16 | IMPLEMENTED, descriptive | `100(Q_t/Q_c−1)`, percent lift with positive control and source-backed comparable exposure. Absolute difference and percentage-point difference stay separate. |
| F17 | IMPLEMENTED | Delivery CTR `100 clicks/impressions`, percent, and pure segment CTA helper `100 CTA clicks/starts`, clicks per 100 starts. Video retrieval and treatment assessment are deferred. |
| F18 | DEFERRED | `settled Q >= stated minimum` for express evidence floors. Funding and eligibility rules are later work. |

Additional supported delivery ratios are CPC `S/clicks` in USD per click, CPM `1000S/impressions` in USD per thousand impressions, and qualifying efficiency `Q/S` or `100Q/S` in outcomes per dollar or per $100. Funnel conversion uses a caller-verified nested cohort, `100 converted/entered`. The owned selected packets contain no matched funnel series, so the engine does not emit a release-wide funnel conversion or infer conversions from impressions, clicks, or starts.

## Financial and measurement findings

- Six of the 16 scored requests missing a structured unit value provide dated per-ad contribution in their question. A generalized parser preserved the exact signed sentence, request source and date for approved ad identity, with 12 ad-level contextual terms. The dates were 16 June or 15 December 2026, effective and published by the respective case cutoff. The terms explicitly include returns and offer credits. A separately supplied nonzero cost would conflict with that basis.
- Ten requests specify full-budget reservation alternatives. The development check retrieved the latest visible quote for two scoped ad alternatives per case and parsed all 20 quotes. The signed dates were 6 May, 14 May, 2 July, 23 July, or 24 September 2026. The source identifies each as reservation-only and before the separate incentive. These terms cannot support historical net value. The normal case engine leaves historical contribution unresolved on all 30 owned placements across those ten requests. Authorized quote retrieval and projected valuation remain later work.
- Explicit zero amounts remain numeric. A separate required but missing charge leaves the result unresolved. For the structured retained-order basis, the released F05 calculation subtracts a separate incentive only when supplied and applicable. The source field remains blank when absent. The two worked retained-order cases reproduce this convention across all 16 net-value rows.
- All 114 changed-note outcome selections were independently checked. The revised selected count was accepted for 112 individual deliveries under the exact qualifying label and stage. Two operational dashboard values remained provisional. One of the 112 observed rows belongs to a multi-delivery placement and is withheld from the default pooled result because disjointness was not established. A change in note neither certifies nor rules out compatibility; explicit comparisons must still verify it.

## Release and worked reconciliation

Primary and secondary counts below are **scope/ad results**, including historical ineligible scopes. The case columns count at least one available result for that objective or family. The ten multi-delivery scored placements retain spend while their pooled ratios remain incompatible by default. The verified observed-only API is opted into explicitly and produced zero implicit partials in the release-wide default run.

| Metric family | Scored cases available / applicable | Scored available / applicable placements | Sample cases available / applicable | Sample available / applicable placements |
| --- | ---: | ---: | ---: | ---: |
| Cost per qualifying outcome | 418 / 418 | 1,237 / 1,324 | 34 / 34 | 474 / 474 |
| Net contribution | 42 / 52 | 122 / 158 | 2 / 2 | 32 / 32 |
| Confirmed outcome count | 30 / 30 | 91 / 92 | 1 / 1 | 20 / 20 |
| Secondary rate and arithmetic headroom | 500 / 500 | 1,500 / 1,574 | 37 / 37 | 462 / 526 |
| Historical spend, impressions and clicks | 500 / 500 | 1,574 / 1,574 | 37 / 37 | 526 / 526 |
| CTR, CPC and CPM | 500 / 500 | 1,564 / 1,574 | 37 / 37 | 526 / 526 |
| Outcomes per dollar and per $100 | 500 / 500 | 1,490 / 1,574 | 37 / 37 | 526 / 526 |
| Net contribution per media dollar | 42 / 52 | 122 / 158 | 2 / 2 | 32 / 32 |

| State | Scored primary | Scored secondary | Sample primary | Sample secondary |
| --- | ---: | ---: | ---: | ---: |
| Missing | 42 | 52 | 0 | 0 |
| Pending | 30 | 12 | 0 | 64 |
| Provisional | 2 | 0 | 0 | 0 |
| Unresolved financial inputs | 30 | 0 | 0 | 0 |
| Undefined | 10 | 0 | 0 | 0 |
| Incompatible or unverified pooling | 10 | 10 | 0 | 0 |
| Partial by default | 0 | 0 | 0 | 0 |
| Measured zero | 0 | 30 | 0 | 1 |

Ten scored observed zero qualifying counts also produced zero outcome efficiency while their cost per outcome was undefined. Spend independently reconciled to **$1,048,379.31 on 1,584 scored deliveries** and **$34,548.00 on 526 sample deliveries**. No peer contributions or future inputs entered the calculations.

All **37 worked examples** were read only by the development witness. Independent source queries and rational arithmetic matched **270 primary values, 206 numeric secondary values, 64 null secondary values, 266 spend fields, and 266 qualifying count fields**. All 37 residuals matched when passed the already-published allocations as inputs to F09. Net efficiency and one-reversal arithmetic were also independently exercised for the 16 worked net-value rows. There were zero unexplained numerical discrepancies. Placement selection, allocation feasibility, test timing and final guardrail checks were outside this stage.

## Verification

| Check | Actual result |
| --- | --- |
| Initial `git status --short --branch`, `git rev-parse HEAD` | Stage 2.05 changes were staged at entry. They were committed separately during this turn. Stage 2.06 changes stayed separate. |
| `PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` | 74 passed, zero failed, zero skipped. Includes 12 new tests and 62 existing tests. |
| Production import and independent verification | Both modes ran from `/tmp` with absolute paths. An isolated import ran pure arithmetic in a directory without datasets, worked answers or analysis files. |
| `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` in scratch | Exit 0. Ten regenerated JSONs matched byte-for-byte. Phase 09 ran 218 assertions and verified 225 scored pairs. |
| Before/after SHA-256 snapshots | All 131 release files matched the Phase 10 manifest. All 34 existing analysis files matched the starting snapshot. No SQLite sidecars appeared. |
| `git diff --check`, final source review | Expected metric, financial, test, documentation and ignored transcript changes only. |

Local timing on Python 3.14.4 and SQLite 3.46.1. Calculations used already selected owned packets and made **zero database queries or external calls**.

| Input | Owned retrieval | Snapshot selection | Metric calculation |
| --- | ---: | ---: | ---: |
| 500 scored | 1,631.32 ms | 37.49 ms | 383.01 ms |
| 37 sample | 125.69 ms | 13.52 ms | 127.03 ms |

## Acceptance

| ID | Result | Evidence |
| --- | --- | --- |
| AC01 | PASS | Released contract and verified F01–F18 sources inspected. |
| AC02 | PASS | Consumes existing typed selected owned evidence. |
| AC03 | PASS | Applicable formulas independently exercised in release and synthetic checks. |
| AC04 | PASS | Deferred application and formula scope mapped individually above. |
| AC05 | PASS | All 500 scored requests processed. |
| AC06 | PASS | All 37 sample requests processed. |
| AC07 | PASS | All 2,110 owned delivery contributions preserved. |
| AC08 | PASS | Combined historical spend is exactly $1,082,927.31. |
| AC09 | PASS | Exact qualifying event and outcome stage enforced. |
| AC10 | PASS | Money exact, ratios carry original inputs, and presentation uses exact half-even rounding. |
| AC11 | PASS | Explicit compatible pooling sums primitives before division. |
| AC12 | PASS | Unequal cost and rate denominators independently checked. |
| AC13 | PASS | Duplicate delivery IDs rejected and equal spend across distinct IDs counted. |
| AC14 | PASS | Unverified overlap, differing definitions and windows withheld. |
| AC15 | PASS | Nonobserved values cannot contribute to confirmed arithmetic. |
| AC16 | PASS | Opt-in partial results use aligned included spend, counts and exclusion provenance. |
| AC17 | PASS | Measured zero, unavailable inputs and undefined ratios tested. |
| AC18 | PASS | Missing and separately required charges remain absent or unresolved. |
| AC19 | PASS | Six dated cases resolved and ten reservation-only cases verified and withheld for historical net. |
| AC20 | PASS | All 114 changed-note selections assessed independently. |
| AC21 | PASS | Superseded values excluded and selected IDs retained. |
| AC22 | PASS | Owned calculation rejects peer packets. |
| AC23 | PASS | Provenance includes source IDs, coverage, primitive ratios, and financial terms. |
| AC24 | PASS | All applicable numerical worked rows, including expected nulls, matched. |
| AC25 | PASS | Zero unexplained arithmetic discrepancies. |
| AC26 | PASS | All 12 new tests passed. |
| AC27 | PASS | All 62 prior tests passed. |
| AC28 | PASS | Stage 1 scratch rebuild passed. |
| AC29 | PASS | Cutoff bypass rejected and no known future contributions. |
| AC30 | PASS | Original dataset unchanged. |
| AC31 | PASS | Runtime loaded no worked or development-only expected results. |
| AC32 | PASS | Arithmetic executed without queries, external calls or an LLM. |
| AC33 | PASS | Standard-library dependencies only. |
| AC34 | PASS | Release timings, objective and value coverage recorded. |
| AC35 | PASS | Append-only development entry and native session metadata verified. |
| AC36 | PASS | No final guardrail, allocation, optimizer or agent orchestration added. |
