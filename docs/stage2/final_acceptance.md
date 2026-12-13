# Stage 2 final acceptance

The evidence layer is accepted through 2.12. [Acceptance status for every substep](implementation_plan.md#substeps-and-acceptance-gates) · [Stage 3 handoff](stage3_handoff.md)

## 2.11 · Integrated verification

The production suites processed 500 scored and 37 worked requests. They independently reproduced all 270 worked metric rows and applicable report, ownership, guardrail, and source assertions. The new paired witness passed both sides of all 225 scored contrasts through production routes and checked the 50 remaining requests separately. It distinguished published limit versions from versions current under a hypothetical rollout on the cutoff. The pair and worked records are development-only.

| Reconciled baseline | Result |
| --- | --- |
| Owned deliveries and spend | 2,110, USD 1,082,927.31 |
| Historical guardrails | 2,100, with 1,737 PASS, 225 FAIL, 138 UNKNOWN |
| Comparison records | 98 comparisons, 196 arms, 210 assignments |
| Creative and assets | 221 ads, 240 ordered links, 88 paths, 84 hashes |
| Measured video segments | 594 |
| Tool surface | 10 routes, 5,371 first-pass calls with pagination |

The creative tool used to fail if its optional dated clearance query failed. It now returns the independent catalog and asset evidence, sets `clearance_issue`, and leaves the separate constraints tool's source error intact. This additive field changes creative response digests, so use the matching runtime revision to replay Stage 2.10 creative traces. Regression tests exercise the failed query, recovery, oversized output, source and order equivalence on one-item pages, canonical JSON, and fresh replay of a call for each of the 537 requests.

The [handoff](stage3_handoff.md#downstream-boundaries) records the signed financial, shared cap, minimum-outcome, portfolio, pooling, capacity, eligibility and creative cases. Final allocations and recommendations are outside this acceptance scope.

## 2.12 · Performance and isolation

A 175-call profile put 79% of dispatcher time in exact JSON encoding. The targeted encoder change uses the standard-library ASCII string encoder directly and emits primitive JSON tokens without reinitializing a generic encoder for each value. The full ordered response digest and page sizes match before and after. Existing case-local caches stayed in place. Warm calls still run comparison and segment queries. No new cache or query index was needed.

| Release-wide measure | Before | After | Application SQL calls |
| --- | ---: | ---: | ---: |
| Cold initialization | 68.5 ms | 85.6 ms | Startup probes excluded |
| Connection and schema setup | 37.9 ms | 46.2 ms | Startup probes excluded |
| Owned and peer retrieval | 2.671 s | 2.608 s | 3,047 |
| Snapshot selection | 127.5 ms | 123.2 ms | 0 |
| Metrics | 598.9 ms | 576.0 ms | 0 |
| Constraints | 597.1 ms | 580.5 ms | 537 |
| Comparisons | 477.1 ms | 473.1 ms | 537 |
| Creative descriptors and segments | 730.6 ms | 688.9 ms | 537 |
| First-pass tools, 5,371 calls | 16.974 s | 10.197 s | 4,659 |
| Warm tools, same calls | 12.305 s | 5.841 s | 1,075 |
| Consumer serialization, 5,371 results | 10.379 s | 3.777 s | 0 |
| First-pass median and p95 | 1.727 / 8.510 ms | 1.031 / 4.962 ms | |
| Peak RSS | 82.70 MiB | 83.01 MiB | |

The same-host run measured about 40% lower first-pass and 53% lower warm tool time. Stage 2.10's independently instrumented 19.952 s, 2.072 ms median, and 10.778 ms p95 are historical comparison points. The before/after runs here use the same benchmark after the recovery correction, Python 3.14.4 and SQLite 3.46.1. Startup, peak and smaller phase differences are single-run observations. In a separate 150-call warm comparison per route, dispatcher validation, bounds checking and tracing added 0.021 ms for requests, 0.028 ms for owned evidence and 0.027 ms for guardrails to direct retrieval and serialization.

| Response bytes | Unfiltered median | Unfiltered p95 | Focused median |
| --- | ---: | ---: | ---: |
| Metrics | 31,528 | 156,450 | 11,438 |
| Guardrails | 8,431 | 36,749 | 3,720 |
| Constraints | 8,403 | 23,553 | 4,908 |

The largest released response was 219,789 bytes. Other route medians ranged from 312 to 5,929 bytes. Focused results select one scope and ad. Use these byte counts to guide what to fetch and summarize. Token use depends on the future provider and prompt.

The benchmark uses one read-only connection across both registries. Cold startup means new dataset, registries, and connection in the process. It does not flush the OS page cache. The first pass starts a fresh case binding. The warm pass immediately repeats the same calls on that binding. The response digest includes accepted arguments, typed data and source order, so matching digests check cache and wire equivalence. Tool timing includes creation of the canonical JSON and trace digest. Consumer serialization measures a separate `to_json()` call. Query counts exclude startup probes and route setup. Peak RSS is observed over the whole benchmark, including the retained operational traces.

Production-only smoke tests ran all ten routes from scratch with an explicit data root, work products and analysis files absent, then verified connection closure on Python 3.14.4 with SQLite 3.46.1 and Python 3.14.8 with SQLite 3.53.1. The full suite covers URI read-only enforcement on all eight databases and startup failure cleanup. Python 3.11–3.13 were unavailable and remain untested.

## Acceptance gates

| Gate | Result | Evidence |
| --- | --- | --- |
| G01 | PASS | All 537 requests exercised across ten tool routes. |
| G02 | PASS | Independently checked all 37 worked cases and 270 Stage 2 metric rows. |
| G03 | PASS | 225 production pair checks and independent ownership and guardrail checks for the unpaired 50. |
| G04 | PASS | Failure suites cover data isolation, invalid routes, malformed input, settlement, limits, media and serialization. |
| G05 | PASS | Optional clearance failure is isolated, with a recovery regression. |
| G06 | PASS | All accepted exact numerical, temporal and relational baselines reproduced. |
| G07 | PASS | Independent source checks, all-case snapshot trace replay, and tampering tests. |
| G08 | PASS | Unresolved and conditional evidence recorded in the Stage 3 handoff. |
| G09 | PASS | Fresh initialization plus first and repeat delivery of every benchmark call measured. |
| G10 | PASS | SQL counts, page sizes, latency and peak RSS recorded. |
| G11 | PASS | Profiling isolated JSON encoding as the main cost. The optimized encoder preserves every response digest. |
| G12 | PASS | All 5,371 repeated call response digests match, including ordering and source references. |
| G13 | PASS | Filtered size results and 32-item/256 KiB bounds checked. |
| G14 | PASS | Clean isolated tool execution, URI read-only checks, version probes, and connection closure. |
| G15 | PASS | 96 tests passed in 44.801 s, including 90 accepted and six new. |
| G16 | PASS | All requested population and numerical baselines reproduced. |
| G17 | PASS | All 131 release and 34 analytical file hashes unchanged. |
| G18 | PASS | Scratch rebuild reproduced ten outputs byte-for-byte, 218 assertions, and 225 pairs. |
| G19 | PASS | No known leakage, duplicate spend or ownership contamination in the replay and negative tests. |
| G20 | PASS | Isolated runtime ran with the worked answers and analytical files absent. |
| G21 | PASS | Standard-library runtime and a narrow serialization change. |
| G22 | PASS | Acceptance, updated implementation plan, Stage 3 handoff and append-only log delivered. |
| G23 | PASS | Every Stage 2 substep has explicit acceptance status in the implementation plan. |

Verification commands

```sh
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 tests/benchmark_stage2.py
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild
git diff --check
```
