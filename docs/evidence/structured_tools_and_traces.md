# Stage 2.10 · Structured tools and traces

The host creates `EvidenceTools(dataset, reader, registry)` and uses `bind(context, authorized_rollout_on=...)` with a validated context. `CaseTools.call(ToolName, arguments)` returns a typed `ToolResult` with schema version, case, campaign, cutoff, release identity when supplied, accepted arguments, result, sources, pagination, and an optional structured error.

| Tool | Accepted filters and identifiers |
| --- | --- |
| `get_request` | None. Returns the case request and brief fields and text. |
| `get_owned_performance`, `get_peer_evidence`, `get_selected_snapshots` | Optional `delivery_id`. The peer tool keeps its reported outcomes and secondary metrics in detached context. |
| `calculate_metrics`, `validate_guardrails` | Optional `scope_id` and `ad_id`. |
| `get_constraints` | Optional `scope_id`, `ad_id`, and independently host-authorized `rollout_on`. An omitted date keeps the horizon unspecified. |
| `get_comparisons` | Optional `comparison_id`. |
| `get_creative` | Required `ad_id`, optional `delivery_id`, and `inventory` set to `owned` (default) or `peer`. |
| `get_video_segments` | Optional owned `delivery_id`. |

Collection responses accept `offset` through 10,000 and `limit` through 32. Each response has a 256 KiB JSON ceiling. SQL, file paths, arbitrary report keys and caller-specified case, campaign, and evidence cutoff are outside the argument contract. Media results are descriptors. Local file resolution stays in the host-side media reader. The dispatcher serializes finite decimal amounts as exact JSON number tokens and keeps rational comparisons reproducible.

`SourceRef` identifies the source table or file and its real key, with publication, field, and asset hash where applicable. `SourceRef.evidence_entry()` emits the official `source_id` and `detail` fields. Structured comparative sources retain the complete assignment key. Derived values keep selected record IDs, raw coverage and exclusions. Snapshot history can identify superseded records, while current metric citations resolve to selected reports. Shared limit and test words carry their actual request or limit citation.

`EvidenceTools.traces` carries the run's ordered call records. `ToolTrace.to_json()` can be written as one JSON line per call. Each line keeps the case and cutoff, canonical accepted arguments, status, relevant sources, SHA-256 of the exact serialized response, and elapsed nanoseconds. `verify_replay(lines, fresh_run, authorized_rollouts=...)` checks identities, order and redacted error envelopes, and reexecutes dispatched calls to compare their sources and result digests. Arguments rejected before dispatch and unknown tool strings are redacted. Their structured rejection is verifiable without reconstructing the original input. The runtime trace is separate from the development log.

## Verification

The release test independently resolved source keys, publication dates, scoped identities, selected report IDs, historical spend, and exact guardrails across all 537 requests. The replay and tamper tests used fresh read-only sessions, interleaved two cases, and checked that changes to order, accepted arguments, source references, case cutoff or digest are caught.

The release replay made 5,371 calls, including one extra page. Median call time was 2.072 ms and p95 was 10.778 ms, with 19.952 s inside the tools. A warm comparison of 150 calls per route against direct execution and serialization measured median paired dispatcher and tracing overhead of 0.018 ms for requests, 0.022 ms for owned evidence, and 0.038 ms for guardrails. The full 90-test run took 49.745 s.

| Gate | Result | Evidence |
| --- | --- | --- |
| G11 | PASS | Ten validated tool routes exercise all requested capabilities. |
| G12 | PASS | Case and cutoff bound by the host, with only an authorized rollout date accepted. |
| G13 | PASS | Exact JSON decimal tests, finite values, schema and paging checked. |
| G14 | PASS | Independent witnesses resolved the table keys, CSV and brief lines, and asset hashes. |
| G15 | PASS | Recomputed owned delivery spend and exact measured guardrails from source. |
| G16 | PASS | Ordered traces from actual calls replay and reject tampered sources, arguments and digests. |
| G17 | PASS | Boundary tests rejected traversal, foreign resources, overrides, SQL and unbounded page sizes. |
| G18 | PASS | Deterministic replay, cutoff checks and redacted structured rejections verified. |
| G19 | PASS | 537 requests processed through all applicable interfaces. |
| G20 | PASS | 90 production tests passed, including all 83 prior tests. |
| G21 | PASS | 2,110 deliveries, USD 1,082,927.31 and 2,100 measured guardrails reproduced. PASS 1,737, FAIL 225, UNKNOWN 138. Existing selection tests passed. |
| G22 | PASS | All 131 release files and 34 Stage 1 analytical files matched pre-work hashes. |
| G23 | PASS | Independent release cutoff and provenance checks, peer isolation, and rejected scope overrides. |
| G24 | PASS | Standard-library runtime. Intrinsic assets use existing hash-pinned metadata. |
| G25 | PASS | Implementation plan, both stage reports, and append-only development transcript updated. |
| G26 | PASS | Implemented evidence readers, typed tools, and tool verification through Stage 2.10. |

Verification commands

```sh
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild
git diff --check
```

The analytical rebuild ran once in scratch after both substeps. It reproduced the ten generated artifacts byte-for-byte and recorded 218 fixture assertions and 225 scored pair regressions. [Comparison and creative verification](comparison_and_creative_evidence.md)
