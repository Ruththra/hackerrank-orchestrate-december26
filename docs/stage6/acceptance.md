# Stage 6 acceptance

**PARTIAL.** Stage 6 evaluates the published CSV across Evidence, Reasoning and Decision using independent raw-data queries, evidence replay, and exact optimization checks. The runner can withhold a hard-failing output and revalidate one authorized replacement. The original Stage 6 A–U source and explicitly authorized live verification remain open. [Coverage matrix](coverage_matrix.md) · [Stage 7 handoff](stage7_handoff.md)

## Acceptance evidence

| Check | Result |
| --- | --- |
| Worked sample output | **37/37** evaluated, 37 REVIEW, zero hard failures |
| Scored evaluator capability | **500/500** host-generated development plans evaluated, 500 REVIEW, zero hard failures |
| Covered scored routes | 269 creative, 38 video, 57 peer, 109 comparison, 161 experiment, 20 placement-gate requests |
| Archived Stage 4 Fireworks runs | **4/4** deterministic replays from the native traces, 2 PASS and 2 semantic REVIEW |
| Full regression | **183 passed** in 51.448 s, including 16 new Stage 6 tests |
| Dataset integrity | **131/131** files matched committed blob IDs and passed the release SHA-256 rebuild |
| Offline benchmark | **8.221 s** for the 537-case run including scored fixture construction and report output |
| New live usage | **0 provider calls, 0 tokens, USD 0** |
| Historical replay usage | 11 prior Fireworks calls, 203,348 input and 2,726 output tokens, USD 0.046057008 estimated at the recorded model's configured rates |

The worked comparison identities and the decision fields attached to raw figures pass deterministic checks. Original runtime traces are unavailable for the official worked output. The scored set uses the actual host optimizer and Stage 5 services with no model or fabricated traces. The evaluator records all raw and trace-dependent gaps in the per-case reports. Counts describe coverage and cannot establish scored semantic acceptance.

Four archived Stage 4 cases were replayed against the current release using rows reconstructed from their captured decisions. The archived calls used genuine provider responses from Stage 4. This session performed offline replay.

## Detected and corrected

- The first scored fixture sweep reported seven hard failures. Six arose because the evaluator expected to pool treatment deliveries without disjointness proof. The seventh applied a rollout-wide rate threshold to local portfolio legs. The revised evaluator independently checks released arm assignment, signed booking composition, local guardrails, and the combined numerator and denominator.
- Two archived cases initially failed replay because later cases had globally numbered tool calls. Replay now verifies the recorded initial offset and requires consecutive IDs. A mutation test confirms that a gap still fails.
- The Cadbury request's December 13 deadline was expressed as a scheduled review and a result due by that review. The released clearance, one delivery day, and two review days independently produce a December 14 readout.
- Seven feasible named-market trials lacked a controlled proposal in the offline path. The host now binds the original funded creative in the exact requested market and applies the request's single change. Trial affordability and the decision rule are verified without deducting future costs from rollout.
- Failure fixtures exercise future or fabricated citations, off-scope spend, wrong guardrails, invalid monetary JSON, comparison arm changes, unsupported causal language, false test prices and residuals, optimizer/tool trace mutations, and media hash and timestamp corruption. A valid residual repair and an eligible replacement are rechecked. Irreconcilable and invalid replacements retain their original failure.

## Open acceptance gates

The final live released-asset image and video checks, optional live judge, and any later full run require explicit authorization. The Stage 5 live attempt was previously blocked by automatic approval review for its provider destinations and released payload. Local Phase 5.2 proof still supports releasing 26 of 28 served creative gates and 17 of 18 other placement approvals. Stage 6 preserved all five scored zero-spend decisions. No hosted upload checker was exercised.

Reported REVIEW findings include missing genuine run traces, readout or causal interpretation, unreplayed forecasts and creative evidence. A true scored run must supply the matching CSV, per-case traces and full-run usage. The A–U source must be supplied for exact requirement closure.

## Local artifacts

- `analysis/outputs/stage6/final/{sample,scored}/evaluation.md` and `usage_report.md` contain development-only reports.
- `analysis/outputs/stage6/final/summary.json` holds counts and runtime. `analysis/outputs/stage6/archive-verified/` contains the four archived replay results and their original reported usage.
- `analysis/outputs/stage6/release-sha256.txt`, `rebuild.txt` and `regression-final.txt` contain the integrity and regression evidence.
- The append-only transcript remains in `log.txt`. Keep the native coding-session export for submission after the session closes.
