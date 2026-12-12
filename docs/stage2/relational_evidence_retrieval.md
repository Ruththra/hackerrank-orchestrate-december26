# Stage 2.04 relational evidence retrieval

**Status** PASS · 13 December 2026. Stage 2.05 can begin. [Stage 2 plan](implementation_plan.md) · [Verified joins](../../analysis/reports/04_data_relationships.md#safe-retrieval-sequence-and-tested-sql)

## Public interfaces

Use an absolute dataset root and a run-scoped reader with an accepted request registry. Set `PYTHONPATH=code` when running from the repository root.

```python
from pathlib import Path

from agent.evidence import Dataset, open_evidence
from agent.relational import RelationalEvidenceReader
from agent.requests import load_cases

dataset = Dataset(Path.cwd() / "dataset")
registry = load_cases(dataset)
with open_evidence(dataset) as reader:
    retrieval = RelationalEvidenceReader(reader, registry)
    case = next(iter(registry))
    scopes = retrieval.scopes(case)
    owned = retrieval.owned(case)
    peers = retrieval.peers(case)
```

- `RelationalEvidenceReader(reader: EvidenceReader, registry: CaseRegistry)` binds existing run components and verifies orphanable links once per registry. It accepts only the original `CaseContext` instance from the bound registry. Callers cannot supply a different campaign, cutoff, or label to the retrieval methods.
- `scopes(case: CaseContext) -> tuple[ScopeEvidence, ...]` returns the exact case scopes with original dimensions, eligibility, and scope cap.
- `owned(case: CaseContext) -> CaseRelationalEvidence` returns those scopes, the served client ads, and cutoff-visible owned deliveries with both report candidate streams.
- `peers(case: CaseContext) -> PeerEvidence` returns detached peer context separately with `comparison_status = "unassessed"`. Peer scopes have no client eligibility or scope cap.
- Record objects carry the registered `Database` identity and source keys. The packet carries the actual request and brief origins, case and campaign IDs, input mode, cutoff, and release identity when supplied. Each delivery links to scope and ad by their IDs. Ad copy, CTA, and ordered media-reference text are preserved verbatim.

## Joins and evidence boundaries

| Route | Keys and grain | Cutoff and ownership |
| --- | --- | --- |
| Case scopes | Request `case_id` = `case_scopes.case_scopes.case_id`. One row per `scope_id`. | Exact case. Keep eligible and ineligible scope rows as recorded. |
| Owned deliveries and ads | Scope `scope_id` = `delivery_report.delivery_report.scope_id`, then delivery `ad_id` = `main.ads.ad_id`. One row per `delivery_id`. An ad may serve more than one scope. | `delivery_date <= as_of`. Check the ad belongs to the request campaign and has `ad_source = 'campaign'`. A missing or unauthorized catalog reference is an integrity error. |
| Outcome candidates | Scoped `delivery_id` = `outcome_reports.outcome_reports.delivery_id`. Independent lookup by the validated delivery route. One row per `report_id`. | Exact request `success_event`, `stage = 'outcome'`, and `reported_on <= as_of`. Preserve counts, publication and settlement dates, and any measurement definition. |
| Secondary candidates | Scoped `delivery_id` = `secondary_reports.secondary_reports.delivery_id`. Independent lookup by the validated delivery route. One row per `report_id`. | Exact request `secondary_metric` and `reported_on <= as_of`. Preserve numerator, denominator, window in days, publication and settlement. The case limit is in percent. The database provides no separate unit or definition text. |
| Detached peers | Peer ad in the case's campaign context → exact delivered ad → scope with NULL `case_id`. | `ad_source = 'peer'` and inclusive cutoff for delivery dates and both report streams. Preserve visible labels and definitions for later comparability checks. |

Scope and ad lists use their IDs as sort keys. Deliveries are ordered by scope and then delivery ID. Each candidate stream is ordered by publication date and report ID. NULL, measured zero, pending settlement, and all visible revisions are retained. A future-only or absent report has an empty visible candidate tuple. The reader does not expose whether an unseen report exists. Exact labels and any source definitions stay separate when their dimensions or measurement semantics differ.

Each delivery has exactly one spend field. Neither child family joins to its sibling. SQLite stores spend as REAL. The reader converts each observation from its decimal string and rounds to cents using `ROUND_HALF_UP`, consistent with the release audit for nonnegative values. All 2,155 source delivery amounts were already exact cents under that decimal representation. Accumulation uses `Decimal`. Equal spending amounts on distinct delivery IDs each contribute. Scope caps retain their decimal value independently of historical spend.

A run preflight checks scope-less deliveries and both kinds of orphan report links, without returning any orphan record to a case. Duplicate case scopes or deliveries, invalid references, conflicting catalog identity, invalid dimensions and reporting chronology raise `EvidenceError`. Valid empty scopes or candidate lists remain distinct from query failures. Raw historical eligibility does not authorize any allocation.

## Baseline reconciliation

The audited population is all 500 scored and 37 sample requests. It includes cutoff-visible deliveries on exact case-linked scopes, including ineligible historical scopes, with a matching client ad owned by that request's campaign. The grain is one `(case_id, delivery_id)` contribution. On this release each counted delivery ID also occurs globally only once within owned case results. Independent verification reads the five source tables directly and uses a separate Python join to check the exact IDs, per-case counts and cents, and report associations.

| Population | Expected deliveries | Actual deliveries | Expected spend | Actual spend |
| --- | ---: | ---: | ---: | ---: |
| Scored · 500 cases | 1,584 | 1,584 | $1,048,379.31 | $1,048,379.31 |
| Sample · 37 cases | 526 | 526 | $34,548.00 | $34,548.00 |
| Combined · 537 cases | 2,110 | 2,110 | $1,082,927.31 | $1,082,927.31 |

Delivery difference **0**. Spend difference **$0.00**. Duplicate contributions, cross-case violations, cross-campaign violations, and peer contributions to owned spend were all **0**. The unsafe raw join independently reproduced **$1,143,938.89**, an overcount of **$61,011.58**. Kept separately were 812 detached case/delivery pairs and 2,053 visible peer report associations.

The owned route returned 1,194 scopes, 2,183 visible outcome candidates, and 2,064 visible secondary candidates. Of the owned deliveries, 42 had no visible exact outcome candidate and 52 had no visible exact secondary candidate.

## Verification and performance

| Check | Actual result |
| --- | --- |
| Initial `git status --short --branch`, `git rev-parse HEAD`, `git worktree list` | Clean on `main` at `bf63fd36331b1ab27488317371672e3f07b23d1f`, 14 commits ahead of `origin/main`. |
| `PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` | 50 passed, zero failed and zero skipped. Includes 11 new tests and all 39 previously accepted tests. |
| Independent source-record test and synthetic fixtures | Verified exact scopes, ads, delivery IDs, amounts, dates, and visible candidates per case across both modes. Exercised equal spend, cross-case and peer isolation, simultaneous report streams, future-only and pending evidence, duplicate keys, orphan links and explicit query failures. |
| Production import and fixture isolation | Both release modes ran from `/tmp` with the production modules and absolute paths. A separate synthetic process ran without output CSVs or analysis artifacts. |
| `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` in scratch | Exit 0. Ten byte-identical JSON artifacts, 218 Phase 09 assertions and 225 scored pairs rechecked. |
| Before/after SHA-256 snapshots | 131 release files and 34 original Stage 1 files unchanged. No dataset sidecars. |
| `git diff --check`, final status and source review | Expected implementation, tests, documentation, and ignored transcript only. New-file whitespace and documentation links passed. |

Measured wall-clock retrieval in one process on Python 3.14.4 and SQLite 3.46.1. The two mode adapters reused one open connection. Times exclude loading the registry, opening SQLite, and inspecting the query plans. The timings are one local observation.

| Input | Link preflight | Owned retrieval | Peer retrieval |
| --- | --- | --- | --- |
| 500 scored | 1 query · 3.7 ms | 2,000 queries · 1.738 s | 836 queries · 0.760 s |
| 37 sample | 1 query · 3.3 ms | 148 queries · 0.119 s | 63 queries · 0.056 s |

Owned requests with deliveries use four fixed SELECTs. Peer requests use one SELECT for delivery context plus two independent report SELECTs only when peers exist. `EXPLAIN QUERY PLAN` confirmed report lookups use the release's existing delivery/label/publication indexes. SQLite scans small scope or delivery tables internally for some route predicates, with only matching case rows returned. No database indexes, persistent caches, or schema changes were added.

## Acceptance

| ID | Result | Evidence |
| --- | --- | --- |
| AC01 | PASS | Stage 1 joins, cardinalities, schema and accepted Stage 2 interfaces inspected. |
| AC02 | PASS | Existing reader and registry reused through run-scoped binding. |
| AC03 | PASS | 500 scored cases completed relational retrieval. |
| AC04 | PASS | 37 sample cases completed relational retrieval. |
| AC05 | PASS | Independent source reads verified all 1,194 case-linked scopes. |
| AC06 | PASS | Exact catalog identity and request campaign verified per delivery. |
| AC07 | PASS | 2,110 owned delivery IDs reproduced. |
| AC08 | PASS | $1,082,927.31 reproduced with a $0.00 difference. |
| AC09 | PASS | Zero duplicate owned spending contributions. Both legitimate equal-spend deliveries survive the synthetic regression. |
| AC10 | PASS | Zero cross-case deliveries and no substitution by same-campaign scope. |
| AC11 | PASS | Zero unauthorized campaign contributions. Wrong owner and missing ad fixtures rejected. |
| AC12 | PASS | Peer route returned 812 detached case/delivery pairs and zero peer contributions to owned spend. |
| AC13 | PASS | Exact event and outcome stage independently verified. |
| AC14 | PASS | Exact secondary labels, raw count units, window days and the case percentage threshold preserved. |
| AC15 | PASS | Inclusive cutoff and future-only cases independently verified. |
| AC16 | PASS | All visible revisions and NULL values remain unselected candidates. |
| AC17 | PASS | Empty routes remain valid. Orphans, conflicts and query failures raise errors. |
| AC18 | PASS | Source IDs, dimensions, dates, counts, values and settlement retained. |
| AC19 | PASS | SQL ordering, independent expected order and repeated retrieval verified. |
| AC20 | PASS | All 11 new tests passed. |
| AC21 | PASS | All 39 prior tests and Stage 1 scratch regressions passed. |
| AC22 | PASS | All 131 release hashes match. |
| AC23 | PASS | Isolated production workflow ran without worked or generated analysis files. |
| AC24 | PASS | Standard-library code only. |
| AC25 | PASS | Timings and fixed query counts recorded for both release modes. |
| AC26 | PASS | Append-only stage entry and native session metadata verified. |
| AC27 | PASS | Work stops at relational retrieval. |

Stage 2.05 still needs a reusable snapshot-selection policy. Peer comparability, case-specific measurement interpretation, and final spending eligibility remain subsequent work.
