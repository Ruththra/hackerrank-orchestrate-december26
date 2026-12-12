# Phase 01 · Dataset inventory

The kickoff dataset contains **131 files totaling 26,283,365 bytes (25.07 MiB)**. Every path matches the release tree at `44cc3a7`. Both request sets cover all 30 campaign briefs, and all 37 sample requests have worked outputs. The scan found four pairs of byte-identical JPEGs and one campaign brief whose filename slug has no same-named media folder.

This phase follows the [Phase 00 validation](00_pre_analysis_validation.md) and [repository instructions](../../AGENTS.md). The [machine-readable inventory](../outputs/dataset_inventory.json) records one entry per file with its repository-relative path, format, purpose, size in bytes, and SHA-256 hash. It also records CSV headers and row counts, campaign brief IDs and titles, and media filename tokens. The [inventory script](../scripts/dataset_inventory.py) uses Python's standard library and reads the inputs without writing to them. Database checks in this phase covered the file signature. Phase 00 verified read-only opening and integrity for all eight databases.

## File coverage and sizes

| Format | Location | Files | Total bytes | Per-file byte range | Purpose |
| --- | --- | ---: | ---: | ---: | --- |
| CSV | `dataset/` | 4 | 488,637 | 146–263,583 | Scored and sample requests, worked plans, and the output header |
| Markdown | `dataset/campaign_briefs/` | 30 | 22,300 | 623–1,084 | Client objectives and qualifying outcomes, audiences, budgets, and deadlines |
| Markdown | `dataset/output_json.md` | 1 | 4,460 | 4,460 | Definitions and examples for output JSON |
| SQLite | `dataset/` | 8 | 2,355,200 | 81,920–921,600 | Eligibility, limits, creative catalog, performance, and comparisons |
| JPEG | `dataset/media/<slug>/` | 60 | 2,127,028 | 11,723–183,713 | Still creative assets and numbered image sequences |
| MP4 | `dataset/media/<slug>/` | 28 | 21,285,740 | 189,048–3,775,385 | Video creative assets |
| **Total** | **`dataset/`** | **131** | **26,283,365** | | |

The 88 media files span 39 folders and account for 89.1% of the release bytes. The largest file is `dataset/media/jbl/soundgear-sisters-training-1022795287549995.mp4` at 3,775,385 bytes. Use the catalog to select the asset before loading media.

## SQLite resources and when to use them

The eight roles below come from the release documentation. The usage column applies those roles to the allocation task. [Problem statement](../../problem_statement.md#files-provided) · [README dataset guide](../../README.md#dataset)

| Database in `dataset/` | Bytes | Published contents | When the agent should use it |
| --- | ---: | --- | --- |
| `case_scopes.sqlite` | 217,088 | Case-specific markets, audiences, placements, eligibility, and scope caps | Retrieve scopes by `case_id`. Use eligibility and scope limits to constrain rollout and keep peer observations in their documented context. |
| `ad_limits.sqlite` | 184,320 | Ad-specific spend or fulfillment limits | Check applicable caps before assigning money to an ad in an otherwise eligible placement. |
| `ads.sqlite` | 81,920 | Ad catalog with client and peer creatives, copy, calls to action, and media paths | Resolve delivered ads using `ad_id`. Check `ad_source` and follow the catalog media reference if a creative detail could affect the decision. |
| `delivery_report.sqlite` | 204,800 | Historical ad delivery, dates, impressions, engagement, and spend | Find deliveries for the relevant scopes and obtain the spend and delivery cohort for outcome analysis. |
| `outcome_reports.sqlite` | 921,600 | Funnel and qualifying-outcome snapshots, publication dates, and measurement definitions | Use delivery-linked evidence available by `as_of` to compute the request's primary metric. |
| `secondary_reports.sqlite` | 417,792 | Secondary counts, denominators, and observation windows | Assess the request's secondary limit against the relevant cohort and account for reporting maturity. |
| `ab_tests.sqlite` | 221,184 | Completed comparison designs and deliveries assigned to each arm | Reconstruct relevant arms available by the cutoff, compare both metrics, and check which changes the design isolates before citing a result. |
| `video_segment_metrics.sqlite` | 106,496 | Playback and CTA engagement by timestamp range for selected videos | Use it when exposure to a specific interval could change a creative recommendation or test. Use qualifying outcome evidence to judge funding. |

## Requests, documentation, and creative media

| Resource | Verified inventory | When the agent or evaluator should use it |
| --- | --- | --- |
| [`marketing_requests.csv`](../../dataset/marketing_requests.csv) | 500 unique scored cases, 13 columns, 263,583 bytes | Start each scored decision with the question, `as_of`, budget, decision deadline, objective, outcome, and secondary rule. Emit one result for each supplied ID. |
| [`sample_marketing_requests.csv`](../../dataset/sample_marketing_requests.csv) | 37 unique sample cases, the same 13 columns, 20,268 bytes | Exercise the same retrieval and planning workflow before the scored run. |
| [`sample_output.csv`](../../dataset/sample_output.csv) | 37 worked plans, 8 columns, 204,640 bytes | Match samples by `case_id` and use the worked plans for output-shape and evaluator development. They are development examples. |
| [`campaign_briefs/`](../../dataset/campaign_briefs/) | 30 briefs with unique embedded `campaign_id` values, one per campaign in each request set | Resolve the shared campaign brief and interpret the client's qualifying outcome and business constraints alongside the case-specific request. |
| [`output.csv`](../../dataset/output.csv) | Header only, 8 columns, 146 bytes | Check the serializer's exact column order. The solution API generates the scored `output.csv` at the repository root. |
| [`output_json.md`](../../dataset/output_json.md) | One JSON field guide, 4,460 bytes | Check array shapes, statuses, source citations, and request-specific fields such as test feasibility while serializing and validating results. |
| [`media/`](../../dataset/media/) | 60 JPEGs and 28 MP4s, 23,412,768 bytes combined | Inspect a referenced asset when what viewers saw or heard changes placement fit, a creative recommendation, or test design. Cite the specific image detail or video timestamp. |

## File relationships and naming

- **Verified in the files.** Request identifiers use `case_<digits>` and have different widths, such as `case_01` and `case_643`. The 500 scored and 37 sample IDs are disjoint, and the sample request IDs exactly match the worked output IDs. Numeric suffixes have gaps, so enumerate the CSV rows as supplied.
- **Verified in the files.** Both request CSVs contain `campaign_01` through `campaign_30`. Brief filenames use lowercase brand slugs such as `amazon.md`; the brief body supplies the join key, for example `campaign_18`.
- **Documented relationship.** Start from `case_id` for scopes and `campaign_id` for the brief. Follow `scope_id` to deliveries, `ad_id` to the catalog, and delivery identifiers to performance evidence and relevant comparison arms. Use the catalog media path for creative retrieval. Phase 01 verified the request-to-brief and sample-to-worked-output matches. Database-side joins and media-reference coverage remain for schema analysis. [Problem statement](../../problem_statement.md#input)
- **Verified filename pattern.** All 88 media files use a brand folder, a descriptive filename, and at least one long numeric token. Fourteen JPEGs have a trailing two-digit suffix across three groups (two CHAGEE groups of three and one DailyObjects group of eight). Two IKEA preview filenames have two long numeric tokens. The numeric tokens and suffixes are useful for inspection. Their meanings and correspondence to database IDs are unverified.

## Missing, unexpected, and redundant resources

- **Verified release coverage.** All documented resource types and all 131 paths from the starter commit are present. No empty source files or extra files under `dataset/` were found. Presence alone leaves record-level completeness open.
- **Verified naming asymmetry.** `fanout.md` (`campaign_13`) has no `media/fanout/` folder. The media folders named `anker-soundcore`, `best-buy`, `dunkin`, `ford-pro-uk`, `gong-cha-vietnam`, `google-pixel`, `lindt`, `meesho`, `new-balance`, and `square` have no matching brief filename. The release documents both client and peer creatives, so these could be peer assets. Verify their roles through the catalog. Fanout's media requirements and any dangling catalog references are unresolved.
- **Verified byte redundancy.** Four SHA-256 groups contain two paths each. Byte comparison confirmed that CHAGEE's `tiramisu-teas-1-1714832280077078-01.jpg` through `-03.jpg` match the correspondingly numbered `tiramisu-teas-2-1891550318706123` JPEGs. IKEA's `wall-anchoring-dresser-1642332730796213.jpg` matches `wall-anchoring-family-safety-1471885648118788-preview-1642332730796213.jpg`. Preserve the release paths and associated catalog records. A content hash can reuse media inspection while eligibility, delivery, copy, and outcome evidence remain tied to the original records. Visual similarity among other files was outside the inventory.

## Reproduce

```bash
python3 analysis/scripts/dataset_inventory.py
```

The script writes `analysis/outputs/dataset_inventory.json`, which is ignored by Git under the existing artifact policy. Two runs produced identical JSON bytes. Source hashes matched the pre-foundation snapshot, and Git reported no change in `dataset/`.
