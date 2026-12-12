# Stage 2.03 request and brief retrieval

**Status** PASS · 12 December 2026. Stage 2.04 can begin. [Stage 2 plan](implementation_plan.md) · [Data access foundation](data_access_foundation.md) · [Published inputs](../../problem_statement.md#input)

## Public interface

Run with `PYTHONPATH=code` from the repository root, or set it to the absolute `code/` directory. Instantiate the existing `Dataset` with an absolute root and an optional release identity. The request layer does not require an open SQLite connection.

```python
from pathlib import Path

from agent.evidence import Dataset
from agent.requests import InputMode, load_cases

dataset = Dataset(Path.cwd() / "dataset")
scored = load_cases(dataset)
case = next(iter(scored))
assert scored.case(case.request.case_id) is case
assert scored.campaign(case.request.campaign_id) is case.requirements
samples = load_cases(dataset, mode=InputMode.SAMPLE)
```

- `load_cases(dataset: Dataset, *, mode: InputMode = InputMode.SCORED) -> CaseRegistry` parses one selected UTF-8 CSV and each registered brief once. Use `InputMode.SAMPLE` explicitly for samples. The registry preserves input order and shares immutable brief objects within the run.
- `CaseRegistry.case(case_id: str) -> CaseContext` and `campaign(campaign_id: str) -> CampaignRequirements` perform exact lookups. Iteration yields `CaseContext` records. `campaigns` is a read-only mapping.
- `Dataset.brief_files() -> tuple[SourceFile, ...]` discovers Markdown files in the registered brief directory in deterministic order and delegates path validation to `Dataset.brief()`.
- `EvidenceError` identifies invalid requests, invalid or ambiguous briefs, duplicate IDs, and unknown case or campaign IDs. CSV parse errors carry the relative source and start line where available. Duplicate cases identify both lines. A file with any invalid record fails the load before a registry is returned.

## Field mapping and precedence

| Source | Production representation |
| --- | --- |
| CSV `case_id`, `campaign_id`, `question` | Exact identity strings and original question, including quotes and newlines. The CSV origin provides its relative path, selected mode, physical start and end lines, and release ID when supplied. |
| CSV `as_of`, `decision_deadline` | Calendar `date` from ISO `YYYY-MM-DD` text. The evidence cutoff and decision deadline retain distinct roles. Same-day deadlines are accepted. |
| CSV `budget_usd`, `outcome_value_usd`, `incentive_cost_usd` | Exact nonnegative USD `Decimal` amounts. The last two may be blank and then become `None`. Explicit zero stays numeric. Raw CSV values are preserved. |
| CSV `objective`, `success_event` | Released objective enum and exact event label. The brief's primary metric and qualifying outcome remain verbatim descriptions. |
| CSV `secondary_metric`, `secondary_operator`, `secondary_limit_pct` | Exact report label, inclusive operator enum (`<=` or `>=`), and a `Decimal` on the 0–100 percent scale. |
| Brief heading and `Campaign ID` field | Client and campaign title from the heading and exact embedded campaign ID for joining. Filename and media directory names play no role in identity. |
| Brief `Primary metric`, `Qualifying outcome`, `Decision deadline` | Verbatim text. A relative deadline, measurement condition, or approval statement remains source-backed prose. |
| Brief `Total budget`, `Testing allowance` | Exact USD `Decimal` from the brief's labeled formats. The allowance is a campaign-level ceiling. Availability for an individual case depends on that case's own terms. |
| Brief body and additional labeled fields | Raw UTF-8 text and labeled fields with physical line references. The released briefs have no labeled unit economics or secondary thresholds. Those typed fields come from the request when supplied. |

`CaseContext.budget_usd` always returns the case's remaining request budget. The total campaign budget and testing allowance remain visible on the brief. `budget_conflict` flags a case balance above the total for review and preserves both source amounts. The request supplies the structured cutoff, decision deadline, objective, event label and guardrail. Both sources retain their original wording for any case-specific qualification, economics, or approval question that requires later interpretation. [Validated field mapping](../../analysis/reports/03_data_quality.md#request-brief-and-worked-example-validation) · [Budget precedence](../../analysis/reports/05_business_metrics.md#budget-capacity-and-proposed-tests)

## Verification

| Check | Actual result |
| --- | --- |
| Initial `git status --short --branch`, `git rev-parse HEAD` | Clean on `main` at `49c24c3b5551b4a7c832656e29f6cb18a5d1e047`, 13 commits ahead of `origin/main`. |
| `PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` | 39 passed, zero failed, zero skipped. Includes 14 request/brief tests and 25 data-access tests. |
| Independent CSV and Markdown source reads | Verified input order, typed and raw values, exact labels, provenance and one matching brief for all 500 scored and 37 sample cases. Registered 30 distinct campaign briefs. Found zero duplicate or ambiguous mappings, invalid request records, or structured budget conflicts in the release. |
| Missing economics | 464 scored and 35 sample outcome values are blank. Incentive cost is blank in 490 scored and all 37 sample rows. Sixteen scored net-value requests need contextual terms for a missing structured outcome value. No fabricated defaults are applied. |
| Isolation and import | Both modes loaded in a separate Python process with only the two production modules and registered fixture files. Neither output CSV nor any analysis JSON was present there. Imports and both full release modes also worked from `/tmp` using absolute paths. |
| `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` in scratch | Exit 0. All ten JSON outputs matched byte-for-byte. Phase 09 executed 218 checks and rechecked 225 scored case pairs. |
| SHA-256 snapshots before and after | All 131 release files match each other and the Phase 10 manifest. All 34 original Stage 1 files remained unchanged. No database sidecars appeared. |
| `git diff --check`, final status and source review | Whitespace and documentation links verified. Only the approved ingestion module and its source registration, tests, documentation, and ignored transcript changed. |

## Acceptance

| ID | Result | Evidence |
| --- | --- | --- |
| AC01 | PASS | Stage 1 mappings and accepted Stage 2.02 code and tests inspected. |
| AC02 | PASS | Reused `Dataset`, `SourceFile`, path validation, and `EvidenceError`. |
| AC03 | PASS | All 500 scored rows parsed. |
| AC04 | PASS | All 37 sample rows parsed. |
| AC05 | PASS | All 30 briefs registered by embedded identity. |
| AC06 | PASS | Independent reads checked 537 exact request-to-brief mappings. |
| AC07 | PASS | Immutable request, campaign requirements, and case context models are implemented. |
| AC08 | PASS | All event and guardrail labels and brief qualifying terms match the original source. |
| AC09 | PASS | Both dates independently checked. Malformed dates and reversed timing fail explicitly. |
| AC10 | PASS | Remaining case budget governs. Brief total and testing allowance remain separate. |
| AC11 | PASS | All amounts and thresholds use exact `Decimal` values. |
| AC12 | PASS | Blank optionals, measured zero, malformed values, and unresolved source terms remain distinct. |
| AC13 | PASS | Duplicate and unknown IDs and ambiguous brief fields fail with source context. |
| AC14 | PASS | Two explicitly selected modes parse independently, even with malformed inactive CSV contents. |
| AC15 | PASS | CSV line ranges, brief lines, paths, raw text, and release identity verified. |
| AC16 | PASS | Both modes ran in an isolated fixture containing no output files or analysis artifacts. |
| AC17 | PASS | All 14 new production-interface tests passed. |
| AC18 | PASS | All 25 Stage 2.02 tests and the Stage 1 scratch checks passed. |
| AC19 | PASS | All 131 original file hashes unchanged. |
| AC20 | PASS | Standard-library dependencies only. |
| AC21 | PASS | Usage, mapping, precedence, and limitations documented here. |
| AC22 | PASS | Authentic append-only turn and native session metadata verified. |
| AC23 | PASS | Changes stop at typed request and brief retrieval. |

Later stages still need to interpret dated economics and policy text and use the request cutoff to select relational evidence. The input formats and source locations are verified for that work.
