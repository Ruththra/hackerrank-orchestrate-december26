# Stage 7 coverage matrix

`docs/stage7/requirements.md` was absent from the checkout and its Git history. This matrix uses the explicit Stage 7 request, official contract, and verified handoffs. Exact A–S reconciliation remains open.

| Requirement | Implementation and evidence |
| --- | --- |
| Verify release, deadlines, destinations and spend | Live HackerRank challenge context; release fingerprint; explicit participant approval for Fireworks and Google Gemini; durable cumulative budget ledger |
| Run a representative pilot | Three scored cases jointly exercised released image/video, allocation, a completed comparison, and a priced experiment. Original failures and replacement traces are retained |
| Execute all scored cases with genuine reasoning | Native Stage 5 model/tool loop, `code/scored.py`, `code/checkpoints.py`, and the live run database |
| Bound concurrency, retries and provider spending | Worker pool with isolated read-only readers, media concurrency limit and rate-limit cooldown, per-case checkpointing and atomic attempt reservations |
| Evaluate the published plan independently | Stage 6 raw release checks, evidence/optimizer replay and bounded selective semantic judgment. Audit reasons and uncertainty remain visible |
| Preserve original failures and revalidate corrections | Prior results and audit findings are retained separately. A correction can replace an earlier selected plan only after independent checks |
| Generate official artifacts and instructions | Scored runner writes the root CSV and matching reports/traces. The archive builder and cross-artifact verifier validate submission-ready sets. [Reproduction](reproduction.md) |
| Verify scope and integrity | Scored case ID set, strict CSV and matching traces, reports regenerated from usage evidence, regression run, 131 release hashes, credential scan |
| Preserve transcript and Stage 8 handoff | Append-only root log, completed exports governed by the [official trace instructions](../../agent_trace_instructions.md), [Stage 8 handoff](stage8_handoff.md) |
