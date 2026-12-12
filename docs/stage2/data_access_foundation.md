# Stage 2.02 data access foundation

**Status** PASS · 12 December 2026. Stage 2.03 can begin. The implementation follows the local release schema and the approved Stage 2.01 audit. [Stage 2 plan](implementation_plan.md) · [Repository audit](repository_audit.md) · [Verified schema](../../analysis/reports/02_database_schema.md)

## Initialization and use

Run from the repository root with `PYTHONPATH=code`, or set `PYTHONPATH` to the absolute `code/` path from any directory. The module uses Python 3.11+ standard-library APIs. Startup probes SQLite window functions and schema metadata.

```python
from pathlib import Path

from agent.evidence import Database, Dataset, open_evidence

# From the repository root. Applications can pass any absolute dataset path.
dataset = Dataset(Path.cwd() / "dataset")
scored = dataset.request_csv()
sample = dataset.request_csv(sample=True)
catalog = dataset.database_file(Database.ADS)
brief = dataset.brief("campaign_briefs/amazon.md")

with open_evidence(dataset) as reader:
    rows = reader.query(
        "SELECT ad_id FROM main.ads ORDER BY ad_id LIMIT :limit",
        {"limit": 3},
    )
```

Use the same reader across a run in the creating thread. The caller owns the context and its lifetime. Exiting the context closes the connection on success or failure. If initialization fails, the caller receives an error before any reader is yielded. Startup validates table identities, column types, required nullability, primary keys and the snapshot uniqueness keys. It also runs `quick_check` once per database. Additional columns are accepted when the required schema is intact.

Use `EvidenceReader.query(sql, parameters=())` only from trusted Python retrieval code. Own the statement and identifiers in that code, bind all values, and specify `ORDER BY` wherever the consumer needs ordering. It returns a list of `sqlite3.Row` results. Only a successful query with no matching records returns an empty list. The connection opens each SQLite file with URI `mode=ro`. It also enables `query_only` and a SQL authorizer that limits queries to reads of registered tables. Model-facing tools should pass typed lookup arguments to fixed queries and never select SQL or file paths from model output.

### Registered database identities

| `Database` member | Release file | SQL reference | Verified rows |
| --- | --- | --- | ---: |
| `ADS` | `ads.sqlite` | `main.ads` | 221 |
| `CASE_SCOPES` | `case_scopes.sqlite` | `case_scopes.case_scopes` | 1,239 |
| `DELIVERY_REPORT` | `delivery_report.sqlite` | `delivery_report.delivery_report` | 2,155 |
| `OUTCOME_REPORTS` | `outcome_reports.sqlite` | `outcome_reports.outcome_reports` | 4,571 |
| `SECONDARY_REPORTS` | `secondary_reports.sqlite` | `secondary_reports.secondary_reports` | 2,193 |
| `AD_LIMITS` | `ad_limits.sqlite` | `ad_limits.ad_limits` | 792 |
| `AB_TESTS` | `ab_tests.sqlite` | `ab_tests.ab_tests` | 210 |
| `VIDEO_SEGMENT_METRICS` | `video_segment_metrics.sqlite` | `video_segment_metrics.video_segment_metrics` | 594 |

The ads catalog is the read-only `main` database. Adapt Stage 1 SQL from `ads.ads` to `main.ads`. Each of the seven attached sources retains its release table name as its alias. The analysis uses a separate in-memory main database to stage requests for the audit. [Stage 1 attachments](../../analysis/scripts/data_relationships.py#L227)

### Paths, provenance, and errors

`Dataset(root: Path, release_id: str | None = None)` canonicalizes the absolute root and verifies registered files and directories. `database_file(database: Database)` and `request_csv(*, sample: bool = False)` resolve fixed sources. `brief(relative_path: str)` and `media(relative_path: str)` accept paths relative to the dataset root in the appropriate directory. They reject absolute paths, parent segments, symlinks outside the registered directory, missing files and inappropriate file types. Media lookup checks a short JPEG or MP4 signature without loading an asset. Stage 2.09 will select the correct media reference from the catalog. The worked sample output has no production accessor.

Each lookup returns a `SourceFile` with a resolved path, dataset-relative identity, caller-supplied release ID when available and a typed database identity when applicable. Release hashes are verified in development, and initialization does not compute a new release hash. The configured dataset is expected to stay stable during a run.

`EvidenceError` exposes a stable `EvidenceErrorCode` and a dataset-relative `source` when applicable. It distinguishes invalid configuration, missing or inaccessible sources, unsupported or unsafe paths, invalid databases, missing tables or columns, incompatible schemas, unsupported SQLite features, connection failures and query failures. Underlying I/O and SQLite errors are preserved as exception causes. Code that exports traces should use the structured fields and review diagnostic text before publishing it. [Production module](../../code/agent/evidence.py)

## Verification results

| Check | Observed result |
| --- | --- |
| `git status --short --branch`, `git worktree list`, `git rev-parse HEAD` | Started clean on `main` at `a2e54834b14b9d3f49629058037d3f17cdb56b8a`, 12 commits ahead of `origin/main`. |
| Python version and SQLite runtime version | Python 3.14.4 and SQLite 3.46.1. Production import and a cross-database CTE succeeded from `/tmp` with absolute paths. |
| `PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` | 25 passed, zero failed, zero skipped. All eight databases validated through the production API, and all 88 unique ad catalog media paths resolved. |
| Main and attachment write rejection | All eight isolated SQLite copies rejected an UPDATE with `SQLITE_READONLY` after the test disabled both the authorizer and `query_only`. No fixture database bytes or sidecars changed. |
| Initialization and failures | Tests verified normal closure, closure after a context body error, closure after rejection of a late attachment schema, repeated runs, and an explicit error for an unavailable SQLite capability. Missing databases were not created. |
| `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` in scratch | Exit 0. All ten regenerated JSONs matched the validated originals. Phase 09 reran 218 assertions and rechecked 225 scored case pairs. |
| Before/after SHA-256 snapshots | All 131 release files matched the Phase 10 manifest and the pre-run snapshot. No SQLite sidecars or temporary files appeared in the dataset. All 34 existing files under `analysis/` matched their starting hashes. |
| `git diff --check` and final status/diff review | No whitespace errors. The expected changes are the production reader, tests, this report and the Stage 2 progress update. The transcript is ignored by Git. |

## Acceptance

| ID | Result | Evidence |
| --- | --- | --- |
| AC01 | PASS | Release instructions, Stage 1 schema and queries, analysis manifest and approved Stage 2.01 materials inspected. |
| AC02 | PASS | `Dataset` centralizes absolute root and registered source validation. |
| AC03 | PASS | Production interface opened and counted all eight release tables. |
| AC04 | PASS | Main and all attachments use read-only URIs with an additional SQL guard. |
| AC05 | PASS | All eight isolated write attempts failed with `SQLITE_READONLY` after removing the SQL guards. |
| AC06 | PASS | Startup validated declared schema against the release. Fixtures rejected wrong types, table/column omissions and incompatible keys while accepting an extra column. |
| AC07 | PASS | Bound query values and attachment URIs, fixed aliases and typed database identities verified. |
| AC08 | PASS | Tests exercised absolute and parent paths, symlink escapes, invalid types, and URI-special paths. |
| AC09 | PASS | Tests verified closure after success, caller failure, and late initialization failure. |
| AC10 | PASS | Explicit errors verified for missing and inaccessible sources, invalid and corrupt files, incompatible schemas, and query or connection failures. |
| AC11 | PASS | Worked output rejected as a path, symlink target and unsupported database route. |
| AC12 | PASS | 25 automated tests passed. |
| AC13 | PASS | Stage 1 scratch rebuild and regression checks passed. |
| AC14 | PASS | 131 input hashes unchanged and no new files in the dataset. |
| AC15 | PASS | Standard-library runtime only. |
| AC16 | PASS | Initialization, source identities, lifecycle, query usage, path rules and errors documented here. |
| AC17 | PASS | Append-only turn recorded and checked against the existing session metadata. The finished native trace is exported after session close. |
| AC18 | PASS | Changes are limited to startup configuration, source validation, trusted read queries and their tests. |

The foundation verifies structure and file identity. Case isolation, report cutoff policy and brief parsing belong to subsequent retrieval stages. The hosted output contract check still belongs to the submission workflow. [Stage 2 sequence](implementation_plan.md#substeps-and-acceptance-gates) · [Hosted header discrepancy](../../analysis/reports/00_pre_analysis_validation.md#open-issues-and-working-assumptions)
