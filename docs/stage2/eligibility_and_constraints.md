# Stage 2.08 · Eligibility and constraints

`agent.constraints.ConstraintReader(reader, registry).retrieve(selected, metrics, rollout_on=...)` returns a typed `ConstraintPacket` with placements keyed by case, scope, and ad. It uses one bound ad-limit query per case through the existing read-only reader. The packet carries budget and testing allowance, source scope dimensions, observed metrics and guardrails, restrictions, separate scope and ad ceilings, shared caps, portfolio rules, bookings, and test quote ingredients. Dated records carry source IDs and text, and quotes and prices use exact decimals. [Schema](../../analysis/reports/02_database_schema.md#ad_limitssqlite)

Ad-limit and request shared-cap publication is filtered at `as_of`. A caller-supplied rollout date determines effectivity. Selection uses descending effective date then publication date and exposes equal-ranked sources. Conflicting terms leave selection unresolved. When the highest-ranked term expires, selection reports expiry. Exact expiration wording is applied inclusively when supplied. Visible terms effective after cutoff remain identifiable even when no horizon is supplied.

Eligibility covers source inventory constraints. A denied scope, exhausted case balance, explicit zero cap or capacity, or closed inventory can block. Approval restrictions, unresolved limits, missing ceilings, and capacity counts without a known unit keep inventory unresolved. A scope cap applies across its placements. The local ceiling is the minimum of the known scope and selected ad ceilings, with shared and portfolio checks retained separately. Eligibility leaves metric guardrails, projections, test approval, and purchases to the downstream decision. Visible fixed-price and test quote terms remain reviewable with their applicability metadata.

## Verification

The independent release join used read-only source tables, a Python join by case, campaign and ad, and an independent date ranking. The source population reconciled **792** ad-limit versions. At the same hypothetical cutoff horizon, **608** were applicable, **68** were visible and future-effective, and **116** were unpublished. The visible population includes 18 explicit capacities, 17 of them zero. The one positive capacity is 12 with an unspecified unit. Tests cover zero and missing caps, valid and unknown capacity units, expiration, conflicting ties, future publication, and scope isolation.

| Inventory eligibility | Eligible | Ineligible | Unresolved |
| --- | ---: | ---: | ---: |
| Scored, no horizon | 557 | 505 | 512 |
| Worked, no horizon | 223 | 293 | 10 |
| Scored, hypothetical cutoff horizon | 944 | 522 | 108 |
| Worked, hypothetical cutoff horizon | 228 | 297 | 1 |

The replay found 18 shared-cap cases, 20 indivisible fixed-price booking records, and two portfolio cases with three linked options each. It verified test pricing, enrollment minima, available users, throughput, review time, and mutually exclusive slots where supported. It independently reconciled all 20 signed reservation quotes across ten scored cases to exact price, contribution, separate incentive, scope and ad, dates, and wording. It also preserved 12 contextual terms across six other cases. Historical contribution stays unresolved where the finances apply only to reservations.

| Gate | Result | Evidence |
| --- | --- | --- |
| G08 | PASS | Case, campaign, scope and ad identities reconciled for all 537 cases. |
| G09 | PASS | 608 applicable, 68 future-effective, and 116 unpublished under the previous audit's cutoff horizon. |
| G10 | PASS | Release and synthetic checks distinguish absent, zero, binding, future, expired, and conflicting constraints. |
| G11 | PASS | Scope and capacity facts, 18 shared caps, portfolio terms and source citations retained. |
| G12 | PASS | Per-placement catalog ownership verified, and the reader rejects peer and foreign-registry packets. |
| G13 | PASS | Ten scored reservation cases and all 20 signed quotes matched the release. |
| G14 | PASS | The historical calculation remains separate from reservation pricing and preserves 12 contextual terms. |
| G15 | PASS | Typed budget, placement, version, reservation, fixed booking and test quote contracts exposed. |
| G16 | PASS | 83 production tests passed, including 74 prior and nine new. |
| G17 | PASS | Existing report selection tests passed. Historical totals reconcile to 2,110 deliveries and USD 1,082,927.31. |
| G18 | PASS | All 131 release files and 34 analytical handoff files match the pre-work hashes. |
| G19 | PASS | Independent publication and ownership checks, foreign-registry rejection, and existing isolation tests passed. |
| G20 | PASS | Standard-library runtime only. |
| G21 | PASS | Plan, stage verification records, and append-only development transcript updated. |
| G22 | PASS | Implementation ends at the Stage 2.08 evidence and constraint packet. |

Verification commands

```sh
PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild
git diff --check
```

The analytical rebuild ran once in scratch after both implementation steps. All ten generated artifacts matched byte-for-byte and the analytical checks replayed 218 assertions and 225 scored pairs. [Guardrail verification](guardrails.md)
