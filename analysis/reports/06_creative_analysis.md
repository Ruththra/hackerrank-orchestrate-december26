# Phase 06 · Multimodal creative analysis

The audit covers **221 ads** (207 client and 14 peer), **88 media paths**, **594 video segment reports**, **98 comparisons**, and the creative evidence route for **537 requests**. All 60 JPEGs were visually reviewed. For all 28 MP4s, I reviewed four timestamped overview frames and sampled another 60 frames across all 20 distinct comparison playback windows with segment records. The [creative extract](../outputs/creative_analysis.json) contains ad-level descriptions, ordered file links and hashes, timestamped observations, metrics, comparison designs and delivered payloads, and case-specific source IDs.

The [analysis script](../scripts/creative_analysis.py) attaches the released databases read-only and reuses the [Phase 04 cutoff joins](04_data_relationships.md). FFprobe supplies technical metadata. FFmpeg supplies frames and audio measurements. Manually reviewed observations are stored with the asset SHA-256 and sampling coordinates. The source review builds on [Phase 00](00_pre_analysis_validation.md), [Phase 01](01_dataset_inventory.md), [Phase 02](02_database_schema.md), [Phase 03](03_data_quality.md), and [Phase 05](05_business_metrics.md).

## Inventory and feature taxonomy

| Resource or layer | Verified coverage | Interpretation |
| --- | --- | --- |
| Ad catalog | 207 `campaign` and 14 `peer` rows. The extract preserves the exact copy, CTA label, brand, campaign ID, and case-visible delivery associations for every ad. | Compare caption, actual brand and offer, CTA, asset, and delivery context separately. Script counts and price/promotion tokens are screening cues. They do not by themselves translate the text or verify offer eligibility. |
| Images | 60 JPEGs across 11 coded dimension pairs. Examples include 480×600, 720×1,280, and 1,080×1,920. | Review product, colorway, packaging, setting, instructional cues, and visible small text. Preserve CHAGEE and DailyObjects sequence order rather than selecting a thumbnail as the whole asset. |
| Video | 28 MP4s, video-stream durations 6.000–53.933 s. Dimensions are 360×360, 360×450, 360×640, or 640×360. Average rates are about 23.976, 25, 29.97, or 30 fps. | Use the original-video timeline. Coded pixel proportions and probed display aspect ratio are recorded separately. Some masters share an opening while their served excerpt or later scenes differ. |
| Audio and speech | All 28 MP4s have audio streams. The Cadbury graphic video's audio decodes to all-zero signed 16-bit PCM. | The Cursor audio window was tested with Video Understanding, but this session could not perceive the returned audio. Spoken wording is unverified for all 28 videos. Readable on-screen subtitles are visual evidence. |
| Media mapping | 240 ordered ad-to-path links and 84 distinct SHA-256 values. All 88 catalog paths resolve, and all supplied assets are referenced. | The ad remains the attribution identity. Use content hashes to avoid rescanning identical files, including the four pairs documented in Phase 01. |
| Missing creative fields | Three NULL copies, 18 NULL catalog CTAs (16 client and two peer), eight empty attachment fields. All eight attachment-free rows are client ads. | Distinguish text-only from an image or video whose catalog caption is missing. Embedded promotional text or a displayed button can exist even when the catalog CTA is NULL. |

Seven attachment-free ads are Fanout text creatives. The eighth is Starbucks `ad_12`, the text alternative in the Boston comparison. Lovable `ad_115` and `ad_116` and DailyObjects `ad_36` have NULL copy with visual media. The Target file named `airpods-max-product-still-1136690552479592.jpg` depicts separate white in-ear earbuds in the supplied pixels. Its filename alone is insufficient evidence that it shows the over-ear SKU.

## Video playback evidence

Each of the 594 reports resolves to one release video through the delivery and ad. The analysis preserves case, scope, ad, delivery, segment ID, report day, and source offsets. The segment-level measures are:

- Retention = end playbacks ÷ start playbacks × 100. Observed range 33.45–96.68%, with a lower median of 78.48%.
- Drop-off = (start − end playbacks) ÷ start playbacks × 100. Observed range 3.32–66.55%, with a lower median of 21.52%.
- CTA engagement = CTA clicks ÷ segment start playbacks × 100. Observed range 0–14.72 clicks per 100 starts, with a lower median of 0.77. It is a click intensity measure, with no claim of unique converters or qualifying outcomes.

All observed start denominators are positive. Ten rows end 5–19 ms after the FFprobe video stream duration. The extract preserves those published values and exposes the overrun. A display seek should stay within available decoded frames. The audit leaves the cause of the small discrepancies unresolved.

In `case_34`, the scheduled-pickup master shows the pickup-time selector within the reported **4.0–7.8 s** interval. `video-segment_473` records **29 / 549 = 5.28** CTA clicks per 100 starts versus **7 / 980 = 0.71** in the opening (`video-segment_443`). Those counts support considering a selector-first cut for a test. Qualifying orders and the uninstall limit determine whether it merits rollout. Do not sum adjacent interval starts as unique viewers. [Phase 05 engagement arithmetic](05_business_metrics.md#formula-reference) · [Problem statement](../../problem_statement.md#how-to-use-creatives-and-peer-ads)

## A/B creative difference matrix

The JSON supplies all **98 comparison rows at comparison grain**, with every arm and delivery, catalog copy and CTA, ordered file paths and hashes, measured segment windows, the design text (`changed_element`, `held_fixed`, and `assignment_method`), and exact visible spend and primary and guardrail reports. The deterministic checks preserve literal differences and flag additional review. The “CTA” figures below disregard casing and outer whitespace only. “Window” requires measured envelopes for both arms. An envelope describes the span of reported segments. Consult the segments themselves before interpreting gaps.

| Differences observable from the verified payload | Comparisons | What the comparison can support |
| --- | ---: | --- |
| Copy layer only | 52 | Review the actual changed line, audience language, published outcomes, and assignment. A copy layer can contain multiple edits. |
| Copy and CTA | 16 | Evaluate the complete copy-and-button treatment, with an isolated follow-up if attribution matters. |
| Ordered media content | 14 | Compare the served artwork or cut, and inspect all visual changes. A single asset-field change can still change several presentation factors. |
| Reported playback window with the same asset, copy and CTA | 8 | Evaluate the displayed excerpt. Its contents can change even when bytes and caption match. |
| CTA and reported playback window | 4 | Treat changes in the visible footage and CTA as a joint treatment. |
| CTA, ordered media content, and reported playback window | 4 | Treat creative bundle effects as unresolved at single-element level. |

**24** comparisons differ on multiple observable layers. The catalog corroborates **24 explicit CTA-change cues** in the design text under the recorded string checks. The layer count can omit multiple semantic changes within one layer. The notes identify 39 comparisons with possible additional changes or controls in design text, 14 with several deliveries in an arm, and four with differing recorded scope dimensions. After giving explicit assignment problems precedence, the screening categories are 27 with multiple differing layers or scope dimensions, ten with one observed layer and multi-delivery assignment to review, 60 with one observed layer and semantic/control checks still needed, and one with explicit overlap or selection risk. For that last case, `ab-test_596`, the assignment audit leaves household overlap unresolved and describes opt-in response selection. A title or caption interpretation does not make the refill deliveries additive. [Phase 03 assignment and overlap evidence](03_data_quality.md#eligibility-creatives-video-and-comparisons)

Examples of effects that require separating the delivered package from an alleged isolated factor:

- **Postman `ab-test_241` and `ab-test_579`.** Original-size stills show the general API Platform Engineering cover on `ad_211` and Financial Services on `ad_210`. The export also reports a destination change. The URL and actual landing experience were not independently inspected.
- **CHAGEE `ab-test_32`.** The design and served stills show a flavor and cup-composition contrast. There is no isolated cup-count effect. The corresponding positions in two separate three-image sequences are byte-identical; those preview sequences cannot stand in for the served comparison's specific media links.
- **Boston `ab-test_01`.** At $72 each, the video attachment had 12 qualifying orders and 3/25 uninstalls. Text had eight and 1/25. The video had lower historical cost per outcome and failed the 10% guardrail. The attachment comparison pertains to the tested Boston evidence. [Phase 04 worked reproduction](04_data_relationships.md#worked-examples)

## Case-to-creative evidence

All 537 requests have a cutoff-aware map of visible candidate deliveries, ad and scope IDs, selected outcome and secondary report IDs, comparison and video IDs, and applicable dated limit candidates. Separate peer records preserve candidate context and publication dates. The wording screen flags 336 requests (321 scored and 15 sample) for at least one creative or peer cue, including 80 with visual terms and 49 with video or timing terms. It is a review index. A keyword hit alone cannot establish that media must be inspected, and requests outside the screen may still require it. The extract includes 38 focused case reviews drawn from the actual images, playback samples, and dated handoffs.

| Request cases | Verified creative evidence | Source IDs or decision boundary |
| --- | --- | --- |
| `case_638`, `case_639` | Both Amul variants use a storefront image with a lower **Sambhajinagar** address. The checked top 456 rows of the 600-row image retain the hero and slogan and remove the conflicting address. | `ad_71`, `ad_188`, `ab-test_638`, `ab-test_639`. Only `case_638` permits the top-76% crop. `case_639` requires full artwork. |
| `case_78`, `case_588`; `case_93`, `case_454` | Nike `ad_219` shows the white upper and contrasting swoosh, and `ad_218` the black shoe. Apple `ad_214` is dark, while `ad_215` is light silver. | Nike `ad-limit_927–928` and `ad-limit_933–934`; Apple `ad-limit_903–904` and `ad-limit_909–910`. Paired cases clear different visible variants. |
| `case_305`, `case_409`; `case_241`, `case_579` | IKEA `ad_213` shows the written safety headline; `ad_212` depicts the tilted dresser without that heading. Postman covers visibly name different editions. | IKEA `ad-limit_891–892`, `ad-limit_897–898`; Postman `ad-limit_879–880`, `ad-limit_885–886`. Verify cover and actual offered destination separately. |
| `case_388`, `case_455` | Flipkart `ad_216` has English body copy and `ad_217` has Telugu body copy, even though both use the same apparel still and `Shop Now` CTA. | `ad-limit_915–916`, `ad-limit_921–922`. Audience locale and button text cannot stand in for the caption language. |
| `case_127`, `case_612` | AT&T `ad_196` shows the unpriced bring-your-own-phone proposition in the reviewed 1.700–5.400 s window. `ad_197` shows the $25 and four-line card in 7.200–11.600 s. | `video-segment_531–542`; CTA changes along with the window. The priced and unpriced clearance rules differ. |
| `case_126`, `case_228` | Lovable `ad_199` opens with a group-chat problem and typed prompt. `ad_198` displays a populated schedule in its 6.300–11.500 s window. | `video-segment_543–554`. Awareness versus results clearance changes which observation matters. |
| `case_249`, `case_394`; `case_34` | `ad_192` shows order-ahead at 3.432 s inside the 3.900 s window. The long `ad_193` excerpt includes the selector. The short and long variants also have different catalog buttons. | `video-segment_507–518`, `ad-limit_771–772`, `ad-limit_777–778`. Use `video-segment_443` and `video-segment_473` for the separate opener hypothesis. |
| `case_246`, `case_379`; `case_268`, `case_627` | Cursor `ad_206` shows a green-sweater interview angle; `ad_207` shows a presenter behind a laptop. GitHub `ad_202` shows the setup modal at 4.520 s; `ad_203` shows the generated draft and readable Highlights at 11.252 s. | Cursor `video-segment_591–602`; GitHub `video-segment_567–578`. CTA also changes in the Cursor test. Spoken wording remains unverified. |
| `case_71`, `case_192`; `case_216`, `case_456` | JBL `ad_201` shows the side-profile blue clip at 33.832 s; `ad_200` has wider running framing. Samsung `ad_194` shows Quick Share at 9.984 s; `ad_195` shows the earlier conversational excerpt. | `video-segment_555–566` and `video-segment_519–530`. Match wider context versus product fit, and narrative versus feature display, to the individual handoff. |
| `case_376`, `case_536`; `case_391`, `case_435` | Stripe shows a purple title card in `ad_204` versus a payment-method checkout in `ad_205`. Amazon `ad_221` shows a meal table while `ad_220` shows individuals at the same 4.900–10.500 s bounds. | Stripe `video-segment_579–590`; Amazon `video-segment_615–626`. The images cannot confirm the checkout test-mode destination independently. |
| `case_86`, `case_397`; `case_237` | Hershey’s `ad_208` shows a rider holding the bar. The `ad_209` wrapper reads Salted Caramel Creme at 0.372 s. Cadbury `ad_23` visibly shows the gift promise and *Search Cadbury Secret Santa* at 0.800 s. | Hershey’s `video-segment_603–614`; Cadbury `ad-limit_674` and `ad-limit_677` distinguish the silent graphic from the live performer treatment. |
| `case_33` | Meesho is peer context. Its observed assets depict apparel and balloons; any free-delivery or discount language in the referenced copy is a hypothesis source. | Compare caption, offer, and delivery context on their own before attributing impact. Do not route peer ad IDs into client funding. |

Clearance and visual match are necessary placement checks where the client specifies them. They do not override an ineligible scope, failed guardrail, pending settlement, expired limit, or the absence of qualifying outcomes. For example, the Postman edition choice controls suitability even when another arm has stronger historical counts.

## Retrieval strategy and limitations

1. **Deterministic retrieval.** Start from case and `as_of`. Resolve visible deliveries and comparison memberships before retrieving ordered catalog paths, measured intervals, dated handoffs, and exact report IDs. Keep the three separate keys for ad identity, asset content, and delivery/report window. Every processed outcome, guardrail, limit, and segment belongs to the cutoff-visible path.
2. **Cache content and observations.** Use SHA-256 plus media type, extraction settings, and tool version for intrinsic metadata and frame assets. Cache observations by hash, exact source offsets or crop geometry, and prompt/model or manual review version. Keep a thin ad map with copy, CTA, ordered paths, campaign, and source. Cache case-level evidence separately by case, cutoff, selected report IDs, and limit versions. Reusing media descriptions cannot carry one case's spend or eligibility to another.
3. **Reserve multimodal review for interpretation.** File sizes, hashes, codecs, durations, segment math, literal copy and CTA equality, and Unicode-script cues are deterministic. Readable signage, product finish, tiny labels, screenshots, exact performed demo, audio transcripts, visual-only offer interpretation, and attribution across simultaneously changed factors require appropriate multimodal or manual evidence. Inspect high-resolution crops for safety labels, offers, addresses, and qualifiers. Catalog copy and visually embedded CTA text are distinct.
4. **Keep peer inference bounded.** Check objective, audience, placement, offer, and measurement window before using a peer benchmark. Peer creative cues can suggest a controlled variation. Client evidence and client-owned scope/ad pairs govern funding.

**Inspection limits.** Overview and targeted notes describe sampled frames, not every frame or unreadable fine print. All released files were accessible to the local tools. A Cursor clip was passed to Video Understanding for the audio-access check, but audio was unavailable to this model, so no spoken transcript or music-based claim is supplied. Visual frames may show UI text without proving the actual click destination, externally served version, or production approval. Where no interval report exists, the exact played subset of a video remains unresolved. The catalog itself is undated, so a dated delivery or approved handoff anchors its admissible use. Only matched settled performance and credible assignment support causal claims.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/creative_analysis.py
```

The JSON records the actual SQL, FFprobe command, timestamp extraction settings, volume check, and audio silence confirmation. The script regenerates the analytical output using hash-pinned manual observations.
