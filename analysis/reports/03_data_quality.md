# Phase 03 · Dataset quality

**The highest risk is time leakage, followed by double counting snapshots and treating superficially similar metrics or A/B arms as equivalent.** A cutoff-blind scan would expose later-published records directly to **164 requests**. Another **68** requests have a limit already published but effective after `as_of`. Including campaign-level peer candidates brings the exposure screen to **241 distinct requests (208 scored, 33 sample)**. These are exposure opportunities under the screened retrieval paths, including cases where a flagged record would have no effect on a correctly scoped plan.

The [quality extract](../outputs/data_quality.json) contains the full affected IDs, exact counts, severity and handling for 75 named findings, availability per request and delivery, and the source hashes. The [Python audit](../scripts/data_quality.py) reproduces them with read-only SQL and deterministic grouping. The checks use the [Phase 00 validation](00_pre_analysis_validation.md), [Phase 01 inventory](01_dataset_inventory.md), [Phase 02 schema](02_database_schema.md), and their generated JSON. All checks cover the released inputs. Phase 04 remains the place for a complete key, orphan, and join-cardinality audit.

## Cutoffs and evidence coverage

The direct screen follows request → case-linked scope → delivery and its reports. Ad limits are screened on those scopes, including ads with no case delivery. The comparison screen continues from a direct delivery to identifiable companion deliveries. Potential peer retrieval uses the catalog's campaign and peer labels and excludes deliveries already screened in the preceding routes. Peer comparability still depends on objective, audience, and measurement window. The date comparison is strict `> as_of`, so publications on the cutoff day are visible. Undated catalog and scope metadata cannot be tested for historical version leakage. This is a data exposure audit, without a claim that every detected record belongs in the final evidence set.

| Finding ID or route | Columns and record count | Affected requests | Impact and defensive handling |
| --- | --- | ---: | --- |
| `cutoff_direct_ad_limits` · **Critical** | 116 `ad_limits.reported_on` records | 74 scored | A later cap, approval, or finance term can reverse a decision. Apply the publication cutoff before resolving versions. |
| `cutoff_direct_outcome_reports` · **Critical** | 54 `outcome_reports.reported_on` records | 53 scored | Later reports can confirm or revise the primary result. Cite a visible, decision-relevant snapshot. |
| `cutoff_direct_secondary_reports` · **Critical** | 71 `secondary_reports.reported_on` records | 11 scored, 31 sample | Later guardrails can turn unknown into pass or fail. Keep a visible pending state where the settled result is later. |
| `cutoff_direct_ad_limits_effective` · **High** | 68 `ad_limits.effective_on` records published by `as_of` | 68 scored | A known future limit can be applied prematurely. Compare its effective day with the applicable rollout horizon. |
| `cutoff_campaign_peer_candidate_*` · **High** | 12 later `delivery_report.delivery_date` records, 38 later `outcome_reports.reported_on` records, 22 later `secondary_reports.reported_on` records | 28 candidates, including 20 scored and 8 sample | Apply the cutoff before peer benchmarks. Campaign association alone gives no evidence of comparability. |
| `eligible_visible_primary_gap`, `eligible_visible_secondary_gap` · **High** | 32 eligible visible deliveries with pending exact primary counts, 76 with pending exact secondary counts | 31 scored for primary, 12 scored and 31 sample for secondary | Eligibility and historical delivery alone do not establish a fundable choice. Preserve evidence status and leave unsupported spending unallocated. |

There are 232 directly exposed cases after including effective dates. The broader peer screen adds nine previously unflagged cases. The direct date screen found no future `delivery_date` rows, A/B memberships, or video reports. The comparison-companion route added zero late records in this release. The extract's `visibility_summary` enumerates every case by route and `cases[case_id].future_records` names the evidence.

Concrete cutoff witnesses include `case_01` on 2026-06-05 with later settlement evidence `secondary-report_05`, `case_118` on 2026-11-04 with later `outcome-report_1794`, and `case_100` on 2026-05-05 with the later-effective `ad-limit_496`. For `case_59`, the July 25 `ad-limit_738` raises an earlier contribution from $9.20 to $11.45 per qualifying order. The case cutoff is July 24, and the revision says it applies to the next cycle.

The 537 requests have 1,387 eligible, cutoff-visible deliveries with matching campaign ownership on the screened path. Every case has at least one such delivery with both an exact-label numeric primary observation and a defined secondary rate. That is a coverage check. A numeric observation can still be a measured zero, fail its limit, use an incompatible definition, or come from a placement blocked by a cap.

## Missing values, reporting windows, and numeric checks

| Source | Profile and interpretation |
| --- | --- |
| `outcome_reports` | 62 NULL counts, all with a settlement date, and 40 measured zero event counts across funnel and outcome rows. The 4,049 NULL definitions indicate no per-row definition note. The event label, brief, and requested qualifying rule still determine interpretation. |
| `secondary_reports` | 77 NULL numerators, all with a settlement date. There are 95 measured zero numerators, zero NULL denominators, and zero zero-denominator rows. Observed denominators span 6–2,227. A missing report or a future zero remains unavailable or pending at cutoff. |
| `delivery_report` | 1,252 NULL `video_starts` and 903 measured values. NULL means no supplied start count. For an attachment-free or non-video creative a start count may not apply. |
| `case_scopes` | 45 NULL case IDs and eligibility values are detached peer scopes. There are 593 NULL caps and two NULL language values. Preserve absent language and cap fields. |
| `ad_limits` | 774 NULL capacity fields describe spend-only rows. The other 18 have both a spend and capacity limit. |
| `ads` | Three NULL copies, 18 NULL CTAs, and eight empty media values. Read the catalog fields independently. |
| `ab_tests`, `video_segment_metrics` | Zero observed NULLs across their columns. |

The numeric screen found no negative or non-finite values in the examined quantity fields, no secondary numerator outside its denominator, no delivery engagement counter above impressions, and no checked segment start/end or playback bound violation. These checks establish observed bounds and leave measurement comparability to case evidence. Secondary rates must be computed per label and cohort. Success-rate labels can reach 100%, whereas the largest observed `dealer_no_show_rate` is 33.33%. The `>=` cases cannot inherit the usual failure-rate direction. The JSON supplies per-label counts, minima, lower empirical medians, 95th percentile order statistics, and maxima.

| Evidence family | Delivery to publication, min / p50 / p95 / max days | Expected settlement after publication, min–max days |
| --- | --- | --- |
| Outcome | 1 / 3 / 11 / 243 | 2–8 |
| Secondary | 2 / 7 / 13 / 99 | 1–8 |
| Comparison membership | 8 / 12 / 183 / 242 | No settlement field |
| Video segment | 1 / 5 / 85 / 242 | No settlement field |

No dated report in the screened delivery links precedes its delivery. Secondary windows are predominantly 3 days (1,660 rows) or 7 days (502); the other 31 rows span 2, 4, 5, 6, and 8 days. No populated secondary numerator was published before `delivery_date + window_days` in this release. Expected settlement is a date for rechecking the source. It does not supply a count or make an unpublished report visible. [Output field guide](../../dataset/output_json.md)

## Duplicate counting and measurement definitions

There are no exact full-row duplicates in any of the eight SQLite tables. The following groups use the stated coarser business key. A repeated group can represent versions, distinct deliveries, or different creative IDs.

| Finding ID | Records, groups and example cases | Impact and recommended handling |
| --- | --- | --- |
| `repeated_grain_outcome_reports` · **High** | 336 snapshots in 167 `(delivery_id,event)` groups, 136 cases including `case_54` and `case_145` | Treat publications as versions of evidence. Summing snapshots repeats eligible outcomes. |
| `repeated_grain_secondary_reports` · **High** | 153 snapshots in 76 `(delivery_id,metric)` groups, 46 cases including `case_01` and `case_209` | Choose the latest applicable visible observation after checking the window and measure. |
| `repeated_grain_ad_limits` · **High** | 562 records in 194 `(scope_id,ad_id)` groups, 152 cases including `case_100` and `case_59` | Select the approved version for that ad and scope. Do not stack headroom across versions. |
| `repeated_grain_delivery_report` and `repeated_grain_ab_tests` · **Medium** | 20 rows in ten repeated scope/ad/day groups, and 28 assigned deliveries in 14 multi-delivery arm groups. Cases include `case_107` and `case_596` | Nearby keys alone do not establish identical audiences or independent subjects. Use each delivery once and pool only documented disjoint cohorts. |
| `repeated_grain_case_scopes`, `repeated_grain_ads`, `byte_identical_media` · **Medium** | 28 scope rows in 14 equal-payload groups, all detached. Twelve ad rows in six equal-payload groups, 28 cases. Eight media files form four byte-identical pairs, associated with 19 cases through catalog/delivery links. | Preserve identity. Use a hash to reuse visual inspection, with timing, attribution and eligibility tied to the original records. |
| `downward_revision_outcome_reports`, `downward_revision_secondary_reports` · **High** | 105 later outcome rows lowered a prior non-NULL count in 75 cases. Two later secondary numerators fell, in `case_209` and `case_380`. | Do not select a maximum count. Check signed revisions, compatible definitions, and denominators. |
| `measurement_definition_versions`, `measurement_note_flags` · **High** | 130 outcome rows in series with differing nonblank definitions, 63 cases. Wording screen flags 104 rows in 84 cases. | Read the actual text. A cohort review, dashboard denominator or placeholder can change the usable measurement. |
| `alternate_label_secondary_reports` · **High** | 30 secondary rows in ten cases with a label other than the request label. Zero mismatched `stage='outcome'` labels on direct case-linked deliveries. | Match the exact `success_event` and `secondary_metric`. Use stage and definition before pooling, and preserve the operator and percentage scale. |

In `case_54`, `outcome-report_1654` replaces a cumulative count of 228 with a signed count of 108 after excluding existing Samsung households, the wrong device, and later returns. For `case_209`, `secondary-report_2507` gives 101/120 and the later `secondary-report_2506` gives 93/120 for the same target-company share. In `case_189`, `secondary-report_1015` measures `workflow_verification_failure_rate` while the request specifies `correct_practice_org_share_of_workflow_starts`. The data supports treating these as distinct metrics. The audit does not infer an equivalence from the wording or event labels.

## Eligibility, creatives, video, and comparisons

| Finding ID | Evidence | Impact and recommended handling |
| --- | --- | --- |
| `scope_eligibility_limits` · **High** | 109 eligible scopes with unusual cap presence across 102 cases, comprising 80 NULL caps and 29 zero caps. All 468 ineligible scopes lack a cap. | NULL means the file supplies no scope ceiling. Zero means no spend under that cap. Check the eligibility flag independently. |
| `limited_or_blocked_ads` · **High** | 22 limit records in 20 cases. There are 21 zero spend caps, 18 populated capacity caps, and 17 zero capacity caps. Positive observed capacity tops out at 12. | Apply both units and USD constraints where present. Historical delivery in a scope is not rollout approval. |
| `next_cycle_finance`, `net_value_missing_structured_value` · **High** | Ten future finance revisions and 16 scored net-value requests with a blank structured outcome value. `case_36` supplies dated per-ad terms in its question. `case_59` supplies pricing through dated limit reasons. | Read signed terms from the relevant dated evidence and use the request's specific treatment of incentives. A blank structured value is not a zero contribution. |
| `peer_creatives`, `missing_copy`, `missing_cta`, `empty_media` · **High / Medium** | 14 peers with campaign context potentially relevant to 183 requests. Three NULL-copy ads appear in four cases, 18 NULL-CTA ads map to 71 cases, and eight empty attachments map to 35 cases. | Filter by `ad_source` for funding. Inspect combined copy/CTA/media evidence as available. An empty attachment may be an intentional text-only variant. |
| `video_overlap`, `video_boundary_mismatch`, `video_count_bounds` · **High if present** | Zero positive-length overlaps and zero adjacent-boundary count mismatches across all 594 segment rows. No reversed intervals or boundary-count violations. | Use visible segments when they change the decision. Adjacent boundary counts represent continuing playbacks and should not be summed as independent viewers. |
| `comparison_visible_metric_gap` · **High** | All 98 comparisons have two arm labels in the release and cutoff-visible membership in the screened direct cases. Twelve case/comparison pairs with visible membership have incomplete exact-label metric evidence on at least one delivery. | Show the gaps before estimating effects. An observed arm assignment does not guarantee a settled result. |
| `comparison_overlap_or_reconciliation`, `comparison_randomization_not_explicit`, `comparison_overlap_explicit` · **High / Medium** | Audit wording flags 96 assignment rows in 42 cases. Thirty-six rows in 12 cases lack a literal randomization cue in `assignment_method`. Three `ab-test_596` records for `case_596` explicitly say household overlap could not be cleared and describe opt-in responder selection. | Distinguish affirmative reconciliation from evidence of overlap. The keyword screen organizes review and does not classify causality. Pool a refill only when the documented cohort split supports additivity. |
| `comparison_verify_actual_treatment`, `comparison_scope_dimensions_differ` · **High** | 68 rows in 36 cases have copy directing verification or indicating possible differences. Recorded audience sets differ across arms in `case_52`, `case_219`, `case_541`, and `case_596`. | Confirm served creative, CTA, destination, audience, and playback interval against the documented design. Attribute an effect to an isolated factor only when the evidence supports it. |

The media audit resolves all non-empty catalog paths after splitting on newlines. `ad_115` and `ad_116` (Lovable) and `ad_36` (DailyObjects) have NULL copy with media present. Fanout contributes seven empty attachments. Starbucks `ad_12` is the eighth and provides the text-only comparison example. These patterns have usable evidence in other fields and do not establish corrupt inputs.

## Request, brief, and worked-example validation

- **Requests.** The 500 scored and 37 sample IDs are unique and disjoint, and every case maps to one of the 30 briefs. Required text, dates, numeric domains, objective vocabulary, and secondary operators pass the structural checks. All 537 decision deadlines are on or after their `as_of`. Structured request budgets do not exceed the corresponding parsed total brief budgets.
- **Optional economics.** The scored CSV has 464 blank `outcome_value_usd` cells and 490 blank `incentive_cost_usd` cells. The sample CSV has 35 and 37 respectively. These are optional by shape. The 16 net-value cases called out above require contextual terms to interpret their blank value fields.
- **Briefs.** Each supplies a distinct campaign ID, primary metric, qualifying outcome, total budget, testing allowance, and decision deadline. Both money fields parsed for all 30 briefs, with wording preserved in the extract. The check verifies linkage and budget bounds. Case-specific text still controls additional conditions and can supply a more specific qualifying rule.
- **Worked plans.** All 37 match sample IDs and the supplied header, reconcile exactly using decimal arithmetic, fund only case-linked eligible scopes in this check, and serialize JSON array objects. None cites a known dated source after its request cutoff. Undated refs such as case, scope, and ad IDs are preserved separately. These checks cover structural consistency, scope eligibility, and trace dates. They leave full allocation and reasoning verification to later evaluation.

No hard integrity defect was established by the checks in this phase. Pending results, zero or absent limits, dated revisions, forecast constraints, peer records, duplicated creative bytes, and potentially confounded tests are supported release scenarios. The remaining ambiguity is semantic and case-specific, especially effective-date applicability for planned rollout, comparability of source definitions, and the validity of causal aggregation.

## Reproduce and trace findings

```bash
python3 analysis/scripts/data_quality.py
```

The artifact's `sql_by_table` records the actual read-only integrity and primary-key-ordered extraction queries. For example, the extractor ran these queries on `outcome_reports.sqlite`.

```sql
PRAGMA quick_check;
SELECT * FROM outcome_reports ORDER BY report_id;
```

The Python predicates are reproducible in [the audit script](../scripts/data_quality.py). `structural_findings` groups by the printed grain and classifies NULLs and bounds. `metric_findings` orders by publication, compares visible definition and label evidence, and stores revision pairs. `case_quality` computes every request-level cutoff and exact-label availability, and `case_findings` converts those observations to affected IDs. `placement_findings` and `video_and_comparison_findings` contain the cap, catalog, interval, and comparison predicates. `worked_checks` parses the sample arrays, uses Decimal for budget arithmetic, and checks dates of known citations. See each finding's `record_ids`, `case_ids`, `columns`, and `details` for the complete audit trail.

The defensive order is publication cutoff, exact case and delivery context, qualifying metric and compatible measurement window, then eligibility and current caps. Preserve raw records and explicit missing states throughout. Continue to report comparison limits and retained source IDs when explaining the decision.
