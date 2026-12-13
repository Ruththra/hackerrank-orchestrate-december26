# Stage 2.05 temporal filtering and snapshot selection

**Status** PASS · 13 December 2026. Stage 2.06 can begin. [Stage 2 plan](implementation_plan.md) · [Relational evidence](relational_evidence_retrieval.md) · [Release snapshot precedence](../../analysis/reports/04_data_relationships.md#versions-and-limit-horizon)

## Public interface

Use the validated context and existing relational packets. Import from the repository root with `PYTHONPATH=code`.

```python
from agent.temporal import TemporalPolicy, select_owned, select_peers

case = registry.case(case_id)
policy = TemporalPolicy(case)
owned = select_owned(policy, relational_reader.owned(case))
peers = select_peers(policy, relational_reader.peers(case))
for row in owned.deliveries:
    outcome_input = row.outcome.metric_primitives
    secondary_input = row.secondary.metric_primitives
```

- `TemporalPolicy(context: CaseContext)` exposes the request's `cutoff`, `decision_deadline`, and `visible(available_on: date) -> bool`. The ordinary API has no cutoff override.
- `select_owned(policy: TemporalPolicy, packet: CaseRelationalEvidence) -> SelectedCaseEvidence` produces one delivery primitive record with separate outcome and secondary selections. The delivery record has no candidate streams.
- `select_peers(policy: TemporalPolicy, packet: PeerEvidence) -> SelectedPeerEvidence` selects each visible peer event and metric series separately and retains `comparison_status = "unassessed"`.
- `SnapshotSelection` provides the selected report, selection reason, availability, settlement status, known window bounds, changed-measurement indication and visible superseded or ambiguous IDs. Only the observed selection is available through `metric_primitives`. The calculation stage must still validate measurement compatibility and arithmetic requirements.

## Policy and precedence

1. Require the packet to carry the identical validated `CaseContext` from the policy. Verify scope ownership, catalog source and campaign, served links and unique deliveries. A future delivery fails closed without echoing its date or identity. The existing data reader independently bounds the raw case evidence.
2. Apply the inclusive `reported_on <= as_of` cutoff before candidate identity processing or ranking. Exclude future candidates silently, including their identifiers, values, and contribution to revision counts. A later decision deadline does not extend the cutoff. The selector reads no wall clock.
3. Select within the actual release series. Outcome uniqueness is `(delivery_id, event, reported_on)` and the owned route also requires the exact qualifying event and `stage = 'outcome'`. Secondary uniqueness is `(delivery_id, metric, reported_on)` and the owned route requires the exact requested metric. Peer series retain their own labels and definitions.
4. Choose the latest visible publication day independently in each family. Downward or pending revisions replace older rows. Preserve the older IDs in publication order. Identical copies of one source record collapse. Conflicting copies of one ID raise integrity errors. A latest-day tie between distinct IDs produces an ambiguous result with no usable selection. Report IDs provide stable audit ordering only.
5. Classify the chosen row. A NULL count with a settlement date remains pending even after that expected date. A NULL count without a date is missing value. A numeric value paired with an unsettled record or explicit provisional text remains visible for provenance and is withheld from `metric_primitives`. Populated secondary data published before the nominal `delivery_date + window_days` end is partial even when the later cutoff has crossed that end. Explicit outcome reporting spans and partial-export notes are retained when supplied. Multiple conflicting explicit spans and impossible reporting chronology are integrity errors.
6. A published numeric observation without an identified incomplete window or provisional marker is available as a raw observed primitive. Separately recorded publication and expected settlement do not imply each other. The release has no distinct expected publication field. Outcome window bounds remain unknown absent an explicit source span. The original definition remains available for later applicability checks. A changed outcome definition or changed secondary window is flagged, and superseded values are never combined. Stage 2.07 will map evidence to final metric statuses and guardrail verdicts.

The release-specific markers concern reconciliation still pending, open qualification review, provisional or placeholder exports, and explicit partial export wording. No generic prose interpretation or inference from unpublished rows is performed. The raw selected count, numerator, denominator, dates, and measurement information remain accessible for inspection even when arithmetic access is withheld. [Report schema](../../analysis/reports/02_database_schema.md#outcome_reportssqlite) · [Nominal windows and settlement](../../analysis/reports/03_data_quality.md#missing-values-reporting-windows-and-numeric-checks)

## Limit timing

`TemporalPolicy.limit_timing(*, reported_on: date, effective_on: date, rollout_on: date | None = None, effective_through: date | None = None) -> LimitTiming` distinguishes publication visibility, effectivity at the cutoff, and applicability on an explicitly authorized rollout day. An unpublished record returns only an unpublished classification. A known future-effective limit can apply to an authorized later horizon while remaining ineffective at cutoff. A missing or ambiguous horizon is represented by `None`. The decision deadline supplies no default horizon.

For applicable records, `precedence` exposes `(effective_on, reported_on)` for descending ranking within an exact scope/ad series. Equal precedence leaves competing terms unresolved. The schema has no expiry column. The optional `effective_through` is an inclusive last day supplied only when explicitly resolved from source terms. Inconsistent explicit expiry dates are flagged. No limit retrieval, capacity interpretation or budget eligibility was added. [Verified date predicates and precedence](../../analysis/reports/04_data_relationships.md#versions-and-limit-horizon)

An independent source query checked all 792 released limit versions with a hypothetical rollout on each case cutoff. There were 608 applicable, 68 already published but future-effective, and 116 unpublished. This is a timing check across versions before any constraint selection.

## Release reconciliation

The independent witness used direct read-only SQLite attachments and `DENSE_RANK` on the publication-filtered series. It matched every selected and superseded identity and the selected publication dates, including peer series. The separate pre-implementation source query reproduced the Stage 2.04 relational population.

| Owned evidence | Scored | Sample |
| --- | ---: | ---: |
| Requests | 500 | 37 |
| Case-linked scopes | 1,066 | 128 |
| Owned deliveries | 1,584 | 526 |
| Historical spend | $1,048,379.31 | $34,548.00 |
| Visible outcome / secondary candidates | 1,657 / 1,537 | 526 / 527 |
| Selected outcome / secondary snapshots | 1,542 / 1,532 | 526 / 526 |
| Missing outcome / secondary snapshots | 42 / 52 | 0 / 0 |
| Pending outcome / secondary snapshots | 32 / 12 | 0 / 64 |
| Provisional outcome / secondary snapshots | 2 / 0 | 0 / 0 |
| Partial-window outcome / secondary snapshots | 0 / 0 | 0 / 0 |
| Observed measured-zero outcome / secondary snapshots | 10 / 30 | 0 / 1 |
| Superseded outcome / secondary revisions | 115 / 5 | 0 / 1 |
| Ambiguous selections | 0 | 0 |
| Independent ID disagreements / future-data violations | 0 / 0 | 0 / 0 |

Every pending release selection has an expected settlement date after its case cutoff. The 114 scored outcome selections flagged for changed measurement notes still preserve the current note and prior report IDs. The flag indicates a source-note difference and does not establish whether the metrics are compatible. Synthetic tests also exercise already-due but unresolved reports, incomplete windows, zero denominators and same-day conflicts.

| Peer context | Scored | Sample |
| --- | ---: | ---: |
| Detached case/delivery pairs | 760 | 52 |
| Visible peer report associations | 1,948 | 105 |
| Selected peer event / secondary series | 1,520 / 428 | 84 / 21 |
| Superseded / ambiguous peer selections | 0 / 0 | 0 / 0 |
| Observed peer secondary zeros | 108 | 4 |

The combined owned route preserves **2,110 delivery contributions and $1,082,927.31**. No additional or duplicate spend contributions were observed.

## Verification and performance

| Check | Actual result |
| --- | --- |
| Initial `git status --short --branch`, `git rev-parse HEAD`, `git worktree list` | Clean on `main` at `68d0b60a15f3b5fb1d04bdc5a8603d86640aa5d0`, 15 commits ahead of `origin/main`. |
| `PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` | 62 passed, zero failed, zero skipped. Includes 12 new tests and the 50 previously accepted tests. |
| Production import and isolation | Both modes ran from `/tmp` using absolute paths. A separate subprocess imported the four production modules and selected fixture evidence without either output CSV or analytical artifacts. |
| `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` in scratch | Exit 0. Ten regenerated JSON artifacts matched byte-for-byte. Replayed 218 Phase 09 assertions and 225 scored pairs. |
| Before/after SHA-256 snapshots | All 131 release files matched the Phase 10 manifest. All 34 original Stage 1 files remained unchanged. No database sidecars appeared in the dataset. |
| `git diff --check`, final status and source review | Expected source, tests, documentation and ignored transcript changes only. Local documentation links and new-file whitespace verified. |

Wall clock on Python 3.14.4 and SQLite 3.46.1. Retrieval covers both routes and the run link check. Selection uses already loaded packets.

| Input | Relational retrieval | Owned selection | Peer selection | Incremental queries |
| --- | --- | --- | --- | ---: |
| 500 scored | 2.380 s · 2,837 SELECTs | 39.08 ms | 27.40 ms | 0 |
| 37 sample | 0.187 s · 212 SELECTs | 14.51 ms | 3.01 ms | 0 |

## Acceptance

| ID | Result | Evidence |
| --- | --- | --- |
| AC01 | PASS | Stage 1 publication/ranking SQL, status helpers, schemas, and accepted interfaces inspected. |
| AC02 | PASS | Existing registry, reader and typed relational packets reused. |
| AC03 | PASS | Policy binds the exact case context and its request cutoff. |
| AC04 | PASS | All 500 scored requests processed. |
| AC05 | PASS | All 37 sample requests processed. |
| AC06 | PASS | All 2,110 owned delivery contributions preserved. |
| AC07 | PASS | Combined spend remains $1,082,927.31. |
| AC08 | PASS | Publication filter precedes grouping and ranking. |
| AC09 | PASS | Exact outcome event, stage and latest-visible precedence independently matched. |
| AC10 | PASS | Exact secondary labels and independently selected revisions matched. |
| AC11 | PASS | Direct SQLite witness matched selected IDs, dates and superseded IDs. |
| AC12 | PASS | Same-day visible, next-day excluded, even before the decision deadline. |
| AC13 | PASS | Newer pending report retained over an older measured result. |
| AC14 | PASS | Downward corrections matched the witness and synthetic fixture. |
| AC15 | PASS | Publication, expected settlement and maturity stay distinct. |
| AC16 | PASS | Missing, pending, provisional, partial and zero cases tested. |
| AC17 | PASS | Exact duplicate copies collapse. Conflicting identities and latest-day ties fail closed. |
| AC18 | PASS | No future report IDs, values or revision counts exposed. Future deliveries fail without source details. |
| AC19 | PASS | Exact selected and visible superseded provenance retained. |
| AC20 | PASS | Peer event and metric series remain separate with comparability unassessed. |
| AC21 | PASS | Independent SQL check and synthetic boundaries confirm publication and effectivity are independent. |
| AC22 | PASS | One spend record and at most one selected version per applicable series. |
| AC23 | PASS | All 12 new tests passed. |
| AC24 | PASS | All 50 prior tests and the Stage 1 scratch rebuild passed. |
| AC25 | PASS | All 131 original release files unchanged. |
| AC26 | PASS | Isolated runtime required no worked answers or analysis artifacts. |
| AC27 | PASS | Repeated deterministic selection, measured times, zero additional queries. |
| AC28 | PASS | Standard-library code only. |
| AC29 | PASS | Interfaces, rules and remaining semantic questions documented here. |
| AC30 | PASS | Append-only stage entry and native session metadata verified. |
| AC31 | PASS | Implementation stops at temporal evidence and a reusable limit predicate. |
