# Stage 2.07 · Metric status and guardrails

`agent.guardrails.validate_case(evidence, metrics)` returns a `PlacementValidation` for each owned scope and ad. It retains the primary metric, secondary guardrail, applicable minimum outcome check, and signed audit bound when supported. `metric_status()` projects a calculation onto the release vocabulary. `metric_json()` emits the official metric fields and preserves exact decimal JSON numbers. Report timings, calculation coverage, and exclusion reasons remain available on the typed objects. [Release contract](../../dataset/output_json.md#decision_metrics_json)

| Status | Evidence represented |
| --- | --- |
| `confirmed` | Settled, usable evidence, including measured zero. |
| `pending` | Results are expected. The current usable value is null. |
| `unavailable` | Missing, undefined, incompatible, unresolved financial, or otherwise unusable evidence. An observed subset of a cohort lacks proof for the full metric. |
| `partial_window` | Documented incomplete measurement window. The raw snapshot remains cited and the historical calculation withholds a numeric result. |
| `projected` | Sourced forecast counts with a usable denominator, through `evaluate_projected()`. |

`evaluate_guardrail()` uses the exact ratio and a decimal threshold for inclusive `<=` and `>=`. It records signed headroom in percentage points, with positive values on the passing side. It requires complete measurement coverage and explicit pooling authorization for multiple deliveries. PASS, FAIL, and UNKNOWN map to JSON `true`, `false`, and `null`. `minimum_outcomes()` applies F18 to the confirmed count only when the request specifies this condition.

## Verification

The Stage 2.07 suite passed before Stage 2.08 began. The independent release test reselected secondary snapshots from raw report rows and compared rational rates, official statuses, report IDs and worked JSON fields. The suite reconciled all 37 worked requests and 270 reported metric pairs. All ten unverified multi-delivery placements retain UNKNOWN historical guardrails. There were 40 scored requests with explicit minimum settled-outcome requirements.

| Input | PASS | FAIL | UNKNOWN | Placements |
| --- | ---: | ---: | ---: | ---: |
| 500 scored requests | 1,434 | 66 | 74 | 1,574 |
| 37 worked requests | 303 | 159 | 64 | 526 |
| Total | 1,737 | 225 | 138 | 2,100 |

The two signed Spanish routing audits use a fixed 100-checkout denominator with two unresolved checkouts. Case 642 has a 0–2% bound and passes the 2% worst-case limit. Case 643 has a 1–3% bound and fails the same worst-case limit. Both measured guardrails remain pending and UNKNOWN. The bounds sit outside the measured tally.

| Gate | Result | Evidence |
| --- | --- | --- |
| G01 | PASS | Five official statuses exercised, including documented partial windows and forecasts. |
| G02 | PASS | Exact equality and tests on both sides of each operator, including identical rounded display values. |
| G03 | PASS | Measured zero is confirmed, while missing evidence, undefined denominators, and pending reports retain distinct coverage. |
| G04 | PASS | Unknown verdict serializes to null, and full compatible coverage is required before comparison. |
| G05 | PASS | Two signed audit bounds and explicit F18 requirements checked against the source. |
| G06 | PASS | All 270 worked rows reconciled across 37 requests. |
| G07 | PASS | Independent witnesses processed all 537 requests and reconciled 2,100 historical guardrails. |

[Constraint retrieval and shared regression gates](eligibility_and_constraints.md)
