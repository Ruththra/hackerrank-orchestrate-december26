# Stage 3 handoff · Accepted evidence interfaces

The runtime is standard-library Python. Run with `PYTHONPATH=code` or put the absolute `code/` path on the import path. Supply the absolute released dataset root explicitly. Keep one `open_evidence()` connection per run and one `CaseTools` binding per request. Keep the registry, reader, dataset, and release ID consistent throughout the run. [Final Stage 2 acceptance](final_acceptance.md)

```python
from pathlib import Path
from agent.evidence import Dataset, open_evidence
from agent.requests import load_cases
from agent.tools import EvidenceTools, ToolName

dataset = Dataset(Path("/absolute/path/to/dataset"))
registry = load_cases(dataset)
with open_evidence(dataset) as reader:
    tools = EvidenceTools(dataset, reader, registry)
    for context in registry:
        case = tools.bind(context)
        request = case.call(ToolName.REQUEST)
        results = case.call(ToolName.GUARDRAILS, {"limit": 8})
        if request.error or results.error:
            # Handle each tool's structured error in the calling workflow.
            continue
        next_offset = results.page.next_offset
```

| Tool | Evidence and accepted filters |
| --- | --- |
| `get_request` | Case request and brief. No arguments. |
| `get_owned_performance`, `get_selected_snapshots` | Case-owned deliveries or independently selected snapshots. Optional `delivery_id`. |
| `get_peer_evidence` | Detached observations for context. Optional `delivery_id`. |
| `calculate_metrics`, `validate_guardrails` | Deterministic results. Optional `scope_id` and `ad_id`. |
| `get_constraints` | Inventory and budget constraints. Optional scope/ad filters and `rollout_on`. |
| `get_comparisons` | Recorded experiment assignments, coverage and results. Optional `comparison_id`. |
| `get_creative` | Required `ad_id`, optional `delivery_id`, and `inventory` set to `owned` or `peer`. |
| `get_video_segments` | Measured intervals on the original timeline. Optional owned `delivery_id`. |

All collection routes take `limit` from 1 to 32 and return `page.next_offset`. The response ceiling is 256 KiB. Apply filters first and pass only the fields and citations required for the action under consideration. Use `validate_guardrails` for compact statuses and verdicts, `get_selected_snapshots` for report details, and `calculate_metrics` for exact arithmetic and coverage when needed. Keep the full typed payload and source lineage in the host. Follow the selected record IDs for specific claims and use `SourceRef.evidence_entry()` for the published citation shape. Persist traces as JSONL from `EvidenceTools.traces`. `verify_replay(lines, fresh_run, authorized_rollouts=...)` checks fresh results and accepted arguments. [Tool and trace contracts](structured_tools_and_traces.md)

The host must independently authorize any rollout date through `bind(context, authorized_rollout_on=day)`. The constraints call must also supply the matching ISO date to select dated terms. Without it, ad-limit effectivity remains unresolved where the date matters. A failed creative clearance lookup sets `clearance_issue` and leaves usable catalog and asset evidence available. Hold clearance-dependent decisions when that field is present. Use host-side `MediaReader.inspection_source()` with the exact ad, asset order, and an original-video window when applicable. Media paths and inspection bounds stay outside model authority.

The final release-wide rate was 1.03 ms median and 4.96 ms p95 across 5,371 calls. First-pass execution took 10.20 s, with 5.84 s for repeated calls. A focused guardrail response used a median of 3.7 KB and a focused metrics response 11.4 KB. The two tested runtimes were Python 3.14.4/SQLite 3.46.1 and Python 3.14.8/SQLite 3.53.1. [Performance and isolation](final_acceptance.md#212--performance-and-isolation)

## Downstream boundaries

- Settled evidence, measured zero, pending outcomes, projections, and signed worst-case bounds have separate semantics. Preserve UNKNOWN and keep raw arithmetic distinct from display rounding. The ten unverified multi-delivery placements stay unresolved. Six explicit experimental rosters can pool within their recorded comparisons.
- Keep scope, ad, shared and portfolio constraints independent. Eighteen shared-cap cases, forty minimum-settled-outcome cases and two linked portfolio cases have dedicated input evidence. Positive capacity without a unit cannot be priced into feasible spend. Treat unresolved eligibility and missing dates as open inputs.
- Twenty reservation quotes in ten cases apply to projected reservation economics only. Six other cases have twelve contextual ad-level terms whose signed basis must survive downstream.
- Eight attachment-free ads are valid creative records. Ten published segment intervals lack an inspectable range because they exceed verified stream duration. Match the exact served variant and its own dated approval even when bytes match. Treat descriptive experiment differences and sampled media observations within their evidence scope.
- Stage 3 can begin with bounded tool invocation and claim verification. Allocation, feasibility decisions, full multimodal analysis, CSV generation, evaluator verdicts, and submission artifacts belong to later work. The hosted CSV header discrepancy remains open for pre-submission confirmation. [Published contract](../../problem_statement.md#required-output) · [Implementation specification](../IMPLEMENTATION_SPEC.md) · [Validation specification](../VALIDATION_SPEC.md)
