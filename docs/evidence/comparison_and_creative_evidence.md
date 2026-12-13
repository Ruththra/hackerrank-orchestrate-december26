# Stage 2.09 · Comparison and creative evidence

`ComparisonReader.retrieve(selected, comparison_id=...)` uses the case's owned delivery route and cutoff. It preserves each assignment as a comparison, arm, and delivery triple, alongside its publication day, experiment wording, exact scope, and selected snapshots. The reader flags incomplete, conflicting, or unproven membership. It uses the historical metric and guardrail engines for arm results, including pending and incompatible states.

A comparison difference requires a source-backed common exposure basis, matching recorded scope and delivery dates, and compatible settled measurement definitions. Explicitly reconciled disjoint rosters authorize pooling within those experiments. Unverified multi-delivery placements retain their previous status in the case metric engine. Differences are descriptive results. The comparison reader emits neither an inference test nor a causal or projected outcome.

`MediaReader.creative(selected, ad_id, delivery_id=..., constraints=...)` returns the exact catalog copy and CTA, delivery language and other scope dimensions, case request creative conditions, and available dated clearance records for the exact scope and ad. The catalog has no separate headline field. Attachment order comes from the catalog, and a content hash verifies intrinsic asset facts without assigning another variant's performance or approval.

`MediaReader.segments(selected, delivery_id=...)` joins case-owned reports to the exact video and retains original offsets, publication, counts, and derived retention, drop-off, and CTA clicks per 100 starts. The source table supplies no separate measurement-definition column. `MediaReader.inspection_source()` resolves a local, hash-verified asset by ad, attachment order, and optional original-video window.

The packaged [intrinsic media facts](../../code/agent/media_facts.json) contain only asset paths, SHA-256 values, coded dimensions, video-stream duration, and image or sampled-frame observations. These facts come from the existing Phase 06 asset profile and are emitted only when the exact registered path and file hash match. Video observations carry original timestamps and remain distinct from measured intervals. The runtime reads no worked answers or analysis bundle. [Creative analysis and inspection limits](../../analysis/reports/06_creative_analysis.md#retrieval-strategy-and-limitations)

## Verification

The independent replay used direct SQLite reads, source file hashes, and separately verified scope, date, report, and count relationships across all 537 requests.

| Evidence | Reconciled |
| --- | ---: |
| Comparisons | 98 |
| Composite arms and assignments | 196 arms, 210 assignments |
| Arms with multiple deliveries | 14, with six eligible for signed-roster pooling |
| Descriptive differences | 60 primary, 49 secondary |
| Delivered catalog ads | 221, including eight attachment-free ads |
| Ordered attachments | 240 across 88 paths and 84 distinct SHA-256 values |
| Segment reports | 594, including ten intervals exceeding the verified video-stream duration |

Boston `ab-test_01` independently reproduced the treatment-minus-control differences of +USD 3 per qualifying outcome and −8 percentage points of uninstall rate. The refill with unresolved household overlap in `ab-test_596` yielded no differences. Tests also exercised a future assignment, a duplicate assignment across two arms, missing and modified media, and two cases whose identical storefront artwork has different production instructions. The ten out-of-bounds segment reports retain their published offsets and engagement counts and have no inspectable interval.

| Gate | Result | Evidence |
| --- | --- | --- |
| G01 | PASS | Independently reconciled 98 comparisons and 210 assignments. |
| G02 | PASS | Preserved the comparison, arm and delivery key and verified exact membership. |
| G03 | PASS | Direct cutoff and ownership joins, plus a future-row fixture. |
| G04 | PASS | Reused the existing cohort, comparison, and guardrail calculations. Six signed rosters support pooling. |
| G05 | PASS | Unavailable, incomplete, duplicated, and incompatible evidence remains explicit. |
| G06 | PASS | Exact catalog copy, CTA, ad ID, and served-scope language checked for 221 ads. |
| G07 | PASS | Verified 240 ordered links and byte hashes for all 88 asset paths. |
| G08 | PASS | Verified all 594 segment IDs, original offsets, dates and engagement primitives. |
| G09 | PASS | Preserved attachment-free, missing, modified, and out-of-bounds cases. |
| G10 | PASS | Descriptive differences and hash-verified intrinsic observations only. |

[Tool interfaces and shared regression gates](structured_tools_and_traces.md)
