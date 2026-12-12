# Phase 02 · SQLite database schema

The release contains **8 tables, 68 columns, 11 indexes, and 11,975 rows** across eight SQLite databases. There are no views, triggers, or declared foreign keys. All 11 indexes are SQLite autoindexes created by primary-key or UNIQUE constraints. All 88 supplied media paths resolve through the ads catalog once its multiline references are split.

The [schema extract](../outputs/database_schema.json) contains the verbatim DDL, column metadata, ordered keys, index internals, exact counts, column profiles, categorical frequencies, representative rows, and the 254 SQL statements with their bound parameters. The [extractor](../scripts/database_schema.py) opens each input with URI `mode=ro`. This phase builds on [Phase 00](00_pre_analysis_validation.md) and [Phase 01](01_dataset_inventory.md). Cross-database cardinality and orphan checks are scheduled for Phase 04.

## Objects and declared constraints

Each database has one table with the same name as its filename stem. **N** means declared `NOT NULL` and **Y** means the column permits SQL NULL. **D** marks a meaning supported by the [problem statement](../../problem_statement.md#files-provided), [README](../../README.md#dataset), or [output field guide](../../dataset/output_json.md). **I** marks a field-level interpretation inferred from the DDL and rows. Unless listed below, a column has no declared default. The sole declared default is `ads.media_path DEFAULT ''`.

| Database / table | Exact rows | Primary key | Additional UNIQUE key | Autoindexes |
| --- | ---: | --- | --- | --- |
| `ab_tests` | 210 | `(comparison_id, arm_id, delivery_id)` | — | `sqlite_autoindex_ab_tests_1` |
| `ad_limits` | 792 | `limit_id` | — | `sqlite_autoindex_ad_limits_1` |
| `ads` | 221 | `ad_id` | `(campaign_id, ad_id)` | `sqlite_autoindex_ads_1`, `sqlite_autoindex_ads_2` |
| `case_scopes` | 1,239 | `scope_id` | — | `sqlite_autoindex_case_scopes_1` |
| `delivery_report` | 2,155 | `delivery_id` | — | `sqlite_autoindex_delivery_report_1` |
| `outcome_reports` | 4,571 | `report_id` | `(delivery_id, event, reported_on)` | `sqlite_autoindex_outcome_reports_1`, `sqlite_autoindex_outcome_reports_2` |
| `secondary_reports` | 2,193 | `report_id` | `(delivery_id, metric, reported_on)` | `sqlite_autoindex_secondary_reports_1`, `sqlite_autoindex_secondary_reports_2` |
| `video_segment_metrics` | 594 | `segment_report_id` | — | `sqlite_autoindex_video_segment_metrics_1` |

### `ab_tests.sqlite`

Grain is one assigned delivery within a comparison arm. The 210 rows span 98 comparisons, 210 distinct delivery IDs, and two reused arm labels (`arm_01`, `arm_02`). Example `ab-test_01` assigns `delivery_01` and `delivery_02` to different arms, reports both on 2026-06-03, and describes a Starbucks video-versus-text comparison. The assignment fields are prose and can contain audit or confounding details.

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `comparison_id`, `arm_id`, `delivery_id` | TEXT N, all | **D** Recorded comparison, arm, and assigned delivery identifiers. |
| `assignment_method` | TEXT N | **I** Narrative about assignment, cohort or randomization, and sometimes reconciliation. |
| `changed_element` | TEXT N | **D** Description of what varied, sometimes with instructions to check the creative. |
| `held_fixed` | TEXT N | **D** Description of stated comparison controls. |
| `reported_on` | TEXT N | **I** Publication date for this assignment/design record. |

The composite primary key is the only constraint beyond required columns. The table has no campaign field, delivered creative ID, outcome, or test completion timestamp separate from the report date. Comparison estimates must be reconstructed using delivery and report evidence available to the case.

### `ad_limits.sqlite`

Grain is an individual limit record. Multiple records can describe the same `(scope_id, ad_id)`. Of 792 rows, 774 have only a spend limit and 18 have both a spend limit and remaining capacity. No row has capacity alone. The CHECK constraints require nonnegative non-NULL cap values and at least one of the two limits.

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `limit_id` | TEXT N | **I** Identifier of this limit record and potential evidence citation. |
| `scope_id`, `ad_id` | TEXT N, both | **I** Placement and ad to which the limit appears to apply. |
| `max_spend_usd` | REAL Y | **D** Ad-specific spend ceiling in USD. |
| `remaining_capacity` | INTEGER Y | **D** Fulfillment cap. **I** Interpret its unit from the campaign and reason, since the schema has no capacity-unit column. |
| `effective_on`, `reported_on` | TEXT N, both | **I** First applicability date and publication date, respectively. |
| `reason` | TEXT N | **I** Operational rationale, sometimes including stock, placement, or creative acceptance conditions. |

There are 68 rows where the effective date is after publication, 724 with equal dates, and zero where publication is after effectiveness. For `scope_1006/ad_117`, `ad-limit_418` is a provisional limit on July 9, `ad-limit_419` an updated July 14 approval, and `ad-limit_420` a July 19 release reported July 15. All three list $150. Adding them would count successive records as independent headroom. Identify the visible and applicable version for the decision horizon. Tie-breaking and exact effective-date handling for future rollout remain to be confirmed.

### `ads.sqlite`

Grain is one catalog ad keyed by `ad_id`. The redundant UNIQUE key `(campaign_id, ad_id)` adds no extra identity condition when `ad_id) is already globally unique. The CHECK constraint restricts `ad_source` to `campaign` or `peer`.

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `ad_id` | TEXT N | **D** Identifier used to resolve the delivered ad. |
| `campaign_id` | TEXT N | **D** Associated client campaign context, including for peer creatives. |
| `ad_copy` | TEXT Y | **D** Cataloged ad text. |
| `cta` | TEXT Y | **D** Call-to-action label. Case variants such as `Learn More` and `Learn more` are distinct stored values. |
| `media_path` | TEXT N, default `''` | **D** Catalog media reference. **I** Observed encoding is a dataset-relative path, ordered newline-separated paths, or an empty string. |
| `ad_source` | TEXT N | **D** Client campaign creative versus peer creative. |
| `brand` | TEXT N | **I** Brand credited on the creative. |

The catalog contains 207 campaign ads and 14 peer ads across 40 brand labels and 30 campaign IDs. Three campaign ads have NULL copy, and 16 campaign plus two peer ads have NULL CTAs. Eight campaign ads have empty media references, comprising seven Fanout ads and one Starbucks ad. All peer ads have media.

Six ads have multiline references. `ad_103`, `ad_104`, and `ad_106` each reference three CHAGEE images, while `ad_33`, `ad_36`, and `ad_153` each reference eight DailyObjects images. Preserve the listed order. Across the catalog there are 240 path occurrences, 88 distinct paths (60 JPEGs and 28 MP4s), and 64 paths reused by multiple ads. Every path resolves exactly against the release, and every supplied media file is referenced. The ten folder slugs highlighted in Phase 01 all occur on peer ad rows. Fanout's seven catalog rows supply no media paths. A shared path or hash can support reusable visual inspection while variant identity, text, CTA, and performance remain separate.

### `case_scopes.sqlite`

Grain is one scope. The 1,239 rows include 726 eligible, 468 ineligible, and 45 with NULL eligibility and case ID. There are 537 distinct non-NULL case IDs. The CHECK constraints enforce binary eligibility when present, nonnegative spend limits when present, and one of two shapes. A case-linked row must have eligibility. A row without a case ID must have NULL eligibility and cap. The documented role of this detached shape is peer context. For example, `scope_1091` is a California Facebook feed scope with NULL case, eligibility, and cap.

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `scope_id` | TEXT N | **D** Identifier used to retrieve deliveries for a scope. |
| `case_id` | TEXT Y | **D** Request ID for case-linked context; NULL on detached peer scopes. |
| `country`, `region` | TEXT N, TEXT Y | **D** Market and within-market geographic labels. |
| `audience` | TEXT N | **D** Target cohort label. |
| `platform`, `channel` | TEXT N, both | **D** Platform and placement labels, for example `Facebook` and `facebook_feed`. |
| `device`, `os` | TEXT Y, both | **D** Delivery device class and operating or web environment. |
| `language`, `age_band` | TEXT Y, both | **D** Audience language and age labels. Language here describes the scope. |
| `eligible` | INTEGER Y | **D** Scope eligibility, with stored values 1, 0, and NULL. |
| `max_spend_usd` | REAL Y | **D** Scope-level USD ceiling when supplied. |

Observed categories include 20 countries, 63 regions, 225 audience labels, six platforms, 16 channels, three device classes, eight operating environments, 24 non-NULL languages, and 20 age labels. For example, `25-44` and `25–44` both occur. The JSON records exact stored categories and frequencies, including two NULL languages and 593 NULL caps.

### `delivery_report.sqlite`

Grain is one delivery record, carrying a date, scope, and ad. `delivery_01` and `delivery_02` both ran in `scope_110` on 2026-05-26 with spend of $72 each. They have 168 and 132 clicks, respectively. `video_starts` is 1,040 on the first and NULL on the second. CHECK constraints require nonnegative impressions, clicks, interactions, video starts, and spend whenever those fields have values.

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `delivery_id` | TEXT N | **D** Identifier for a delivery and its associated performance evidence. |
| `scope_id`, `ad_id` | TEXT N, both | **D** Delivered placement scope and served ad identifier. |
| `delivery_date` | TEXT N | **D** Delivery calendar day. The schema supplies no publication timestamp for delivery. |
| `impressions`, `clicks` | INTEGER N, both | **D** Impression and click counts for the delivery. |
| `interactions`, `video_starts` | INTEGER Y, both | **D** Engagement counters. **I** The DDL leaves the exact interaction definition open. |
| `spend_usd` | REAL N | **D** Historical delivery spend in USD. |

There are 1,252 NULL `video_starts` values. Preserve NULL as distinct from a measured zero. Repeating the delivery across events, report snapshots, or video intervals repeats its spend in any unaggregated join.

### `outcome_reports.sqlite`

Grain is one event snapshot per delivery and publication day. The `stage` check allows `funnel` or `outcome`; `count` is nonnegative when present. A populated settlement date requires a NULL count and `settles_on >= reported_on`. There are 82 distinct event labels, 2,289 funnel rows and 2,282 outcome rows. For 167 distinct delivery/event pairs, the table contains multiple publications (336 rows in those groups).

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `report_id` | TEXT N | **D** Report evidence identifier. **I** It identifies a snapshot and supplies no ordering guarantee. |
| `delivery_id` | TEXT N | **D** Delivery to which the event is attributed. |
| `event` | TEXT N | **D** Event label to match to the qualifying outcome or a funnel step. |
| `stage` | TEXT N | **D** Funnel versus outcome category. |
| `count` | INTEGER Y | **D** Event count, with unknown or pending counts represented by NULL. |
| `reported_on`, `settles_on` | TEXT N, TEXT Y | **D** Publication day. **I** Expected settlement day for a pending snapshot. |
| `measurement_definition` | TEXT Y | **D** Optional notes about event definition, attribution, qualification, or cohort completeness. |

There are 62 NULL counts and 522 non-NULL definitions (166 distinct). In `delivery_1003 / fulfilled_featured_multipack_order`, `outcome-report_2065` is published December 13 with NULL count and a December 15 expected settlement. The 22 outcomes appear in `outcome-report_2066` on December 16. Apply the decision cutoff to publication, even when the expected settlement is earlier. Read the measurement definition where present before pooling. It may distinguish a reconciled qualifying report from a dashboard placeholder.

### `secondary_reports.sqlite`

Grain is one secondary metric snapshot per delivery and publication day. CHECK constraints require a nonnegative denominator and window, numerator between zero and denominator when populated, a denominator whenever numerator is populated, and a NULL numerator plus `settles_on >= reported_on` whenever settlement is specified. Across 61 metrics, 76 delivery/metric pairs have repeated publications (153 rows).

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `report_id` | TEXT N | **D** Report evidence identifier. **I** It identifies a snapshot. |
| `delivery_id` | TEXT N | **D** Delivery producing the secondary evidence. |
| `metric` | TEXT N | **D** Guardrail metric label. Use the exact request label and operator when evaluating a limit. |
| `numerator`, `denominator` | INTEGER Y, both | **D** Event and opportunity counts. Handle NULL and denominator zero before computing a rate. |
| `window_days` | INTEGER N | **D** Observation-window length in days; observed values are 2, 3, 4, 5, 6, 7, and 8. |
| `reported_on`, `settles_on` | TEXT N, TEXT Y | **I** Publication day and expected settlement day. |

For `delivery_04 / seven_day_uninstall_rate`, `secondary-report_04` is published June 5 with numerator NULL, denominator 28, and settlement June 8. `secondary-report_05` publishes zero out of 28 on June 8. There are 77 NULL numerators. Pool compatible underlying counts before computing rates and evaluate the request-specific limit. A similarly named success metric can have a different direction or cohort.

### `video_segment_metrics.sqlite`

Grain is one reported playback interval for a delivery. CHECK constraints require nonnegative start offsets and start counts, end offset greater than start offset, end counts between zero and start counts, and nonnegative CTA clicks when present. The observed release has zero repeated `(delivery_id, segment_start_ms, segment_end_ms)` groups. The DDL does not make that tuple unique.

| Columns | Declared type and nullability | Business meaning |
| --- | --- | --- |
| `segment_report_id` | TEXT N | **I** Identifier of the segment report. |
| `delivery_id` | TEXT N | **D** Delivery for the playback interval. |
| `segment_start_ms`, `segment_end_ms` | INTEGER N, both | **D** Interval bounds from the start of the original video in milliseconds. |
| `playbacks_at_start`, `playbacks_at_end` | INTEGER N, both | **D** Playback counts reaching each boundary. |
| `cta_clicks` | INTEGER Y | **D** CTA engagement count in the reported interval. |
| `reported_on` | TEXT N | **I** Publication day for the segment measurement. |

For `delivery_03`, the 0–3,000 ms interval drops from 1,180 to 690 playbacks. The 3,000–4,000 ms interval begins at the same 690 and ends at 580. Those counts describe retention across adjoining intervals. Treating them as independent viewers would duplicate exposure. Metric aggregation should respect interval overlap and cohort identity.

## Date coverage and cutoff controls

All non-NULL values in the named date fields parsed as ISO calendar days (`YYYY-MM-DD`). There are no time-of-day or timezone values in those fields. The date bounds below describe the entire release. A case can use only the subset available at its own `as_of`.

| Table | Event or effective date range | Publication date range | Expected settlement range |
| --- | --- | --- | --- |
| `ab_tests` | — | 2025-07-28 to 2026-12-17 | — |
| `ad_limits` | 2026-01-08 to 2026-12-21 | 2026-01-08 to 2026-12-17 | — |
| `ads`, `case_scopes` | — | — | — |
| `delivery_report` | 2025-02-18 to 2026-12-09 | — | — |
| `outcome_reports` | Via delivery | 2025-02-19 to 2026-12-22 | 2026-01-12 to 2026-12-20 |
| `secondary_reports` | Via delivery and `window_days` | 2025-02-21 to 2026-12-25 | 2026-01-18 to 2026-12-23 |
| `video_segment_metrics` | Via delivery and video offsets | 2026-02-05 to 2026-12-12 | — |

Filter deliveries by date, and reports, comparison design rows, segment reports, and limit records by publication before interpreting the evidence. For limits, assess effective dates separately. For outcomes and guardrails, select a relevant visible snapshot within its delivery/event or delivery/metric series instead of summing publication versions. Where report definitions differ, verify they describe the intended measure before choosing a snapshot. Join each evidence family at its own grain before pairing it with delivery spend. Use both arms and their visible outcome windows, and verify that assignment prose supports pooling multiple deliveries.

## Relationships and boundaries

**D** marks links described in the [problem statement](../../problem_statement.md#input) or its file guide. **C** marks candidate keys inferred from context and columns. The arrows show plausible lookup direction with cardinalities left unasserted. PRAGMA metadata confirms that SQLite enforces no foreign keys across these tables.

```mermaid
flowchart LR
    Requests["Request CSVs"]
    Briefs["Campaign briefs"]
    Scope["case_scopes"]
    Limits["ad_limits"]
    Delivery["delivery_report"]
    Ads["ads"]
    Media["Media files"]
    Outcome["outcome_reports"]
    Secondary["secondary_reports"]
    Tests["ab_tests"]
    Video["video_segment_metrics"]
    Requests -->|D case_id| Scope
    Requests -->|D campaign_id| Briefs
    Scope -->|D scope_id| Delivery
    Scope -.->|C scope_id| Limits
    Ads -.->|C ad_id| Limits
    Delivery -->|D ad_id| Ads
    Delivery -->|D delivery_id| Outcome
    Delivery -->|D delivery_id| Secondary
    Tests -->|D delivery_id| Delivery
    Delivery -->|D delivery_id| Video
    Ads -->|D media_path| Media
    Requests -.->|C campaign_id| Ads
```

- **Verified examples.** The release describes design links and the sampled `ab-test_01` IDs appear on corresponding delivery, outcome, and secondary rows. The observed media and request-to-brief file references have full coverage, with request-to-brief coverage previously checked in Phase 01.
- **Unverified candidates.** Check `(scope_id, ad_id)` for limits per served variant and scope. `ads.campaign_id` identifies context across both campaign and peer rows. Using it alone as an allocation join would mix client and peer ads. Validate key coverage, mismatches, eligibility alignment, and join multiplicity in Phase 04.
- **Duplicate-counting risks.** Match an arm by `(comparison_id, arm_id)`. Using `arm_id` alone mixes experiments. Keep report snapshots, cap versions, and segments at their declared or observed grain. ID suffixes and shared assets do not establish chronology or a population partition.

## SQL and reproducibility

The JSON `queries` arrays record the actual statements with bound parameters. The examples below are from the extraction. In the metadata queries, bind the table or index name to `?`.

```sql
SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name;
SELECT * FROM pragma_table_xinfo(?) ORDER BY cid;
SELECT * FROM pragma_foreign_key_list(?) ORDER BY id, seq;
SELECT * FROM pragma_index_list(?) ORDER BY name;
SELECT * FROM pragma_index_xinfo(?) ORDER BY seqno;
SELECT COUNT(*) AS rows FROM "outcome_reports";
SELECT "stage" AS value, COUNT(*) AS rows
    FROM "outcome_reports" GROUP BY "stage" ORDER BY rows DESC, value;
SELECT COUNT(*) AS groups, COALESCE(SUM(n), 0) AS rows_in_groups FROM (
    SELECT COUNT(*) AS n FROM outcome_reports
    GROUP BY delivery_id, event HAVING COUNT(*) > 1
);
SELECT ad_id, campaign_id, ad_source, brand, media_path FROM ads ORDER BY ad_id;
```

```bash
python3 analysis/scripts/database_schema.py
```

The script writes the ignored JSON under `analysis/outputs/`. Samples come from deterministic positions in primary-key order and from targeted evidence queries. Categorical profiles show all observed values for the selected categorical columns. Narrative fields such as assignment text, measurement definitions, and operational reasons have distinct and NULL counts plus example records in the extract.
