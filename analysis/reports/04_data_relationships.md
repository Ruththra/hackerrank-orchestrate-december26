# Phase 04 · Dataset relationships and join validation

All **537 requests** resolve to a campaign brief, case-linked scopes, and cutoff-visible client deliveries. The audit found **zero orphan child references or campaign ownership mismatches** on the intended join paths. Three ineligible scopes have no delivery; 45 detached scopes carry peer evidence. Across 2,110 case-linked deliveries, a wide join of visible rows inflated summed historical spend from **$1,082,927.31 to $3,074,810.93**. Filtering dates alone leaves the duplication intact.

The [relationship extract](../outputs/data_relationships.json) contains 27 measured join profiles with exact degree distributions and unmatched keys. It also includes delivery and source IDs for every case, per-case fan-out, limit sensitivity, worked-example checks, and the executed SQL with bindings and returned row counts. The [audit script](../scripts/data_relationships.py) attaches all eight source databases with `mode=ro`, loads request keys into an in-memory database, and enables `query_only` before auditing. It builds on [Phase 00](00_pre_analysis_validation.md), [Phase 01](01_dataset_inventory.md), [Phase 02](02_database_schema.md), and [Phase 03](03_data_quality.md).

## Declared keys and empirically verified relationships

The DDL declares primary and unique keys within individual databases. It declares **no foreign keys**. The diagram represents the release relationships measured by the audit. The comparison, arm, and media-link entities are derived from rows or ordered path tokens. A crow's foot shows observed multiplicity; it does not add a schema constraint.

```mermaid
erDiagram
    CAMPAIGN_BRIEF ||--|{ REQUEST : campaign_id
    CAMPAIGN_BRIEF ||--|{ AD : campaign_id
    REQUEST ||--|{ CASE_SCOPE : case_id
    SAMPLE_REQUEST ||--|| WORKED_OUTPUT : case_id
    CASE_SCOPE ||--o{ DELIVERY : scope_id
    AD ||--|{ DELIVERY : ad_id
    CASE_SCOPE ||--o{ AD_LIMIT : scope_id
    AD ||--o{ AD_LIMIT : ad_id
    DELIVERY ||--|{ OUTCOME_REPORT : delivery_id
    DELIVERY ||--o{ SECONDARY_REPORT : delivery_id
    REQUEST ||--o| COMPARISON : derived_from_deliveries
    COMPARISON ||--|{ ARM : comparison_id
    ARM ||--|{ ASSIGNMENT : comparison_id_and_arm_id
    DELIVERY ||--o| ASSIGNMENT : delivery_id
    DELIVERY ||--o{ VIDEO_SEGMENT : delivery_id
    AD ||--o{ MEDIA_LINK : ad_id
    MEDIA_FILE ||--|{ MEDIA_LINK : relative_path
```

Detached peer scopes have NULL `case_id` and sit outside the request-to-scope edge. In the matrix, cardinality is for matching keys and the range gives matches per left row, including zero. All non-NULL right-hand keys matched. [Published retrieval context](../../problem_statement.md#input) · [Declared schema](02_database_schema.md)

| Left → right | Key | Observed cardinality | Matches per left row | Key or coverage evidence |
| --- | --- | --- | --- | --- |
| Brief → request; brief → ad | `campaign_id` from brief body or table | 1:N each | 17–21 requests; 5–13 ads | 30 briefs, 537 request links, 221 catalog links. |
| Sample request → worked output | `case_id` | 1:1 | 1 | 37/37; the 500 scored IDs are disjoint. |
| Request → scope | `case_id` | 1:N | up to 4 | 1,194 case-linked scopes and 45 NULL links. |
| Scope → delivery; ad → delivery | `scope_id`; `ad_id` | 1:N each | 0–5; up to 34 | All 2,155 deliveries resolve to both parents. |
| Delivery → outcome report | `delivery_id` | 1:N | up to 4 | Every delivery has at least one report. 4,571 total rows include funnel and outcome records. |
| Delivery → secondary report | `delivery_id` | 1:N | 0–4 | 2,193 rows across 2,096 deliveries. |
| Scope → limit; ad → limit | `scope_id`; `ad_id` | 1:N each | 0–6; 0–24 | All 792 limits resolve to both parents. |
| Delivery ↔ limit | `(scope_id, ad_id)` | N:N | 0–3 | 424 matched pairs produce 793 joined rows. Maximum two deliveries per matched limit. |
| Request → comparison | Case ownership derived from all member deliveries | 1:1 where present | 0–1 | 98 comparisons across 98 cases. Each comparison belongs to one case. |
| Comparison → membership | `comparison_id` | 1:N | 2–3 | 84 comparisons with two deliveries and 14 with three. |
| Comparison arm → membership | `(comparison_id, arm_id)` | 1:N | 1–2 | 196 distinct arms, 210 memberships. |
| Delivery → comparison membership | `delivery_id` | 1:1 where present | 0–1 | All 210 assignments resolve to distinct deliveries. The DDL allows broader reuse across tests. |
| Delivery → segment | `delivery_id` | 1:N | 0–4 | 594 reports for 270 deliveries. |
| Ad ↔ media file | Split `ads.media_path`, then exact dataset-relative path | N:N via links | 0–8 per ad; 1–9 ads per file | 240 ordered links, 213 ads with media, all 88 release files referenced. |
| Worked allocation or metric → scope and ad | Nested `scope.scope_id`, `ad_variant_id` | N:1 on each parent | 1 parent for each key | All 59 allocations and 270 metric rows resolve. All worked metric pairs resolve on `(scope_id, ad_id)`. |
| Worked creative → ad | `ad_variant_id` | N:1 | 1 per recommendation | All seven resolve to their request campaign. Four optional source IDs resolve to the same ad directly or through a visible segment. |
| Worked analyzed arm → comparison arm | `(comparison_id, arm_id)` | 1:1 where used | 1 per worked arm | Four out of 196 arms are present in worked analyses. |

Two N:N joins are valid key matches and poor shortcuts for allocation or aggregation. Request-to-ad on `campaign_id` alone yields **3,956 rows**, including peer ads and client ads outside the requested scope. Outcome-to-secondary on `delivery_id` alone yields **4,681 rows** across 2,096 shared deliveries before case or cutoff filtering. Individual event and metric versions cannot be paired by that key alone.

## Orphans, ownership, and composite-key traps

- **No broken references.** Every non-NULL child key in the join matrix resolved. All 2,110 case-linked deliveries use a `campaign` ad owned by the request's campaign. The other 45 deliveries use `peer` ads and each points to a detached scope. The 14 peer ads belong to ten campaign contexts. Campaign context defines a peer search pool and leaves actual comparability to the request.
- **No mismatch in limits or tests.** All 792 limit rows belong to eligible case-linked scopes and matching client ads, and every limited scope/ad pair has a historical delivery. All 210 comparison rows are attached to the same case and campaign as their counterparts in the comparison. Ineligible scopes can still contribute evidence about a comparison without authorizing spending.
- **Optional coverage.** `scope_1457` (`case_639`), `scope_210` (`case_161`), and `scope_243` (`case_58`) are ineligible scopes without deliveries. Secondary data is absent on 59 deliveries, comparison membership on 1,945, and video segments on 1,885. Limits are absent on 915 scopes. Eight ads have empty media fields. The extract lists every unmatched optional parent and attributable case.
- **Incomplete keys misattribute.** Omitting `ad_id` from the limit join pairs 574 deliveries and limits for different ads across 200 cases. Each arm label is reused across all 98 comparisons. Self-joining assignment rows on `arm_id` alone creates 21,910 directed cross-comparison row pairs. Use both `comparison_id` and `arm_id`, and keep the `delivery_id` in membership identity.
- **Media preserves variant identity.** Six ads have newline-separated path lists. Resolve them in order, and retain the catalog ad identifier even when paths or byte hashes are shared. File relationships establish which released assets the catalog references. They leave effectiveness and treatment isolation to the evidence.

## Versions and limit horizon

| Family | Stable series key | Release series and repeated versions | Observed chronology |
| --- | --- | --- | --- |
| Outcome | `(delivery_id, event)` | 4,402 series, 167 with repeats, up to three reports | Unique publication day within series. `report_id` identifies a snapshot. |
| Secondary | `(delivery_id, metric)` | 2,116 series, 76 with repeats, up to three reports | Unique publication day within series. Retain `window_days` and settlement when comparing snapshots. |
| Ad limit | `(scope_id, ad_id)` | 424 series, 194 with repeats, up to three rows | No ties on effective and publication dates within a series. `limit_id` identifies a version. |

For outcomes and secondary metrics, apply the publication cutoff before sorting or selecting a snapshot. Match the exact event and outcome stage, or exact secondary metric, first. The latest exact-label candidate can be pending even where an older snapshot has a number. Read measurement definitions before using a report as qualifying evidence, and preserve which report was selected.

For limits, the release supports checking two independent tests. Filter to `reported_on <= as_of` to establish what was known, then filter to `effective_on <= rollout_date` to establish candidate applicability. The demonstrated precedence is latest effective date, then latest publication, within the exact scope/ad pair. The query leaves equal-precedence candidates visible if future data introduces a tie.

There are 116 future-published limit records. After removing those, 676 limit versions remain across 255 cases. Every one of the 68 visible future-effective versions takes effect **after** the case's decision deadline, so setting the tested horizon to the cutoff versus the deadline produces zero selection changes in this release. For `case_100`, `ad-limit_496` is published May 5 and effective May 10, after the May 9 deadline. Its reason describes the next allocation window. For `case_59`, the query keeps `ad-limit_737` and `ad-limit_739` and excludes the July 25 next-cycle revision `ad-limit_738` at the July 24 cutoff.

**Unresolved semantics.** The deadline is a decision date. It does not specify when every rollout or proposed test begins. If the request allows a later start, use its explicit horizon and look for supersession or approval terms in `reason`. The DDL supplies neither an end date nor a unit label for capacity and does not define whether any case-specific caps are shared across variants. Request text can impose additional booking or unit rules.

## Fan-out measured from actual queries

All three audited variants use the same 2,110 visible, case-owned deliveries, including rows from ineligible scopes for evidence coverage. The baseline selects one exact-label report per family and delivery. The middle query matches exact labels and keeps every visible version. The wide query left-joins all visible outcome and secondary rows, visible limit versions, A/B memberships, and video segments. Its sums count only the requested outcome and guardrail labels. The remaining joined rows can still multiply those records.

| Query | Joined rows | Historical spend | Qualifying counts | Secondary numerator | Secondary denominator |
| --- | ---: | ---: | ---: | ---: | ---: |
| `case_visible_snapshots` | 2,110 | $1,082,927.31 | 195,727 | 58,022 | 766,144 |
| `fanout_exact` | 2,232 | $1,143,938.89 | 205,446 | 61,688 | 808,950 |
| `fanout_wide` | 6,060 | $3,074,810.93 | 276,135 | 156,191 | 2,104,862 |

The exact-label join alone inflates spend by **5.63%**, and the wide join by **183.94%**. The wide query changes spend in all 537 cases, qualifying counts in 184, the secondary numerator in 527, and the denominator in all 537. Those unequal multipliers can change apparent rates. Release-wide sums are diagnostics across different measures and campaigns. For `case_54`, unreduced exact-label versions turn $4,359.24 and 552 outcomes into $5,812.32 and 780 outcomes. A wide join in `case_01` turns $324 and 5/80 secondary events into $1,188 and 16/340. The full affected case lists and deltas are reproducible from `fanout.by_case`.

## Safe retrieval sequence and tested SQL

1. Bind the request's ID, campaign, cutoff, exact event, and exact guardrail. Resolve the brief by its embedded campaign ID and the scopes by case ID. Retain eligibility as a separate field for later decisions.
2. Resolve deliveries on `scope_id`, require the catalog's `ad_id`, matching campaign, and campaign source, and gate the delivery date at `as_of`. Keep detached peers on a separate path. The peer query gates delivery and report dates and returns candidate rows for an independent comparability check.
3. Apply label, stage, and publication filters before ranking outcome and secondary versions. Join no more than one snapshot from each family back to each case/delivery row. Preserve NULL, zero, source IDs, window, and expected settlement. Check semantic comparability before summing across deliveries.
4. Retrieve comparisons, intervals, creatives, and limit history separately. Use the verified case-bound comparison memberships, enforce each publication cutoff, and read assignment and delivered creative evidence before drawing causal conclusions. Apply a tested explicit rollout horizon and retain the selected limit ID.
5. Accumulate historical spend at unique delivery grain. Deduplication by dollar amount would collapse distinct deliveries with the same spend, such as the two $72 Boston arms. Under a supported pooling rule, add compatible outcome counts and secondary numerators and denominators independently before computing ratios. Verify scope eligibility, scope cap, ad cap, capacity, and the request budget separately for any planned rollout.

The 22 named SQL statements were executed 29 times. The full `case_visible_snapshots` CTE, `limits_at_rollout_date`, `comparison_memberships`, `visible_video_intervals`, `peer_delivery_candidates`, and separate peer-report query are in `sql_execution` in the [extract](../outputs/data_relationships.json). The following predicate and ranking are from the executed primary snapshot CTE.

```sql
SELECT d.case_id, d.delivery_id, o.report_id, o.count, o.reported_on, o.settles_on,
       o.measurement_definition,
       ROW_NUMBER() OVER (
           PARTITION BY d.case_id, d.delivery_id ORDER BY o.reported_on DESC
       ) AS seq
FROM visible_delivery d
JOIN outcome_reports.outcome_reports o ON o.delivery_id = d.delivery_id
  AND o.event = d.success_event AND o.stage = 'outcome' AND o.reported_on <= d.as_of
```

In the complete query, the primary and secondary CTEs are left-joined at `(case_id, delivery_id)` with `seq = 1`. This retains deliveries whose requested report is missing. The script runs the horizon query with both cutoff and deadline bindings for four examples and compares the results to an independent Python selection across all cases.

| Coverage family | Scored requests with rows | Sample requests with rows | Total rows returned |
| --- | ---: | ---: | ---: |
| Case-linked scopes | 500 | 37 | 1,194 |
| Cutoff-visible client deliveries | 500 | 37 | 2,110 |
| Eligible visible deliveries with both exact numeric metrics | 500 | 37 | 1,279 |
| Visible limit versions | 248 | 7 | 676 |
| Visible A/B memberships | 96 | 2 | 210 |
| Visible video reports | 26 | 17 | 594 |
| Visible candidate peer deliveries | 168 | 13 | 812 case/delivery pairs |
| Visible candidate peer reports | 168 | 10 | 2,053 case/report pairs |

The baseline retains the selected primary report on 2,068 deliveries and secondary report on 2,058. These counts include pending reports and do not imply every report is usable. The extract lists the exact selected report IDs or NULL for every visible delivery.

## Worked examples

All 752 worked citations resolve to a unique source and pass the case-context and cutoff screen. All 59 funded scope/ad identities resolve to eligible scopes and matching visible client deliveries. The explicit historical spend and qualifying-count primitives on worked metric rows reconcile where supplied. The two worked completed comparisons reproduce as follows.

| Case / comparison | Arm / delivery | Historical spend | Qualifying results | Secondary evidence | Unit cost |
| --- | --- | ---: | ---: | ---: | ---: |
| `case_01 / ab-test_01` | `arm_01 / delivery_01` | $72 | 12 | 3/25 = 12% | $6 |
| `case_01 / ab-test_01` | `arm_02 / delivery_02` | $72 | 8 | 1/25 = 4% | $9 |
| `case_32 / ab-test_32` | `arm_01 / delivery_517` | $36 | 18 | 2/100 = 2% | $2 |
| `case_32 / ab-test_32` | `arm_02 / delivery_518` | $36 | 12 | 3/100 = 3% | $3 |

For Starbucks, the cheaper arm fails the 10% uninstall ceiling. In its Seattle scope, the later `secondary-report_05` stays excluded at cutoff. The CHAGEE result compares two served stills that differ in more than one element. These checks reproduce those examples' evidence and arithmetic. They provide no generic pooling, attribution, or allocation rule for other cases.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/data_relationships.py
```

This regenerates the ignored `analysis/outputs/data_relationships.json`. It does not alter source datasets, use a model, or generate a submission.
