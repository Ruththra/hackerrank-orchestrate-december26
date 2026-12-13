# Stage 5 · Phase 5.1 Acceptance Report

The [correction record](phase_5_1_corrections.md) supersedes the initial component evidence below where behavior changed. It records the release-backed finance checks and fresh synthetic Gemini image/video evidence.

## Implemented Components

- `code/agent/multimodal.py`: `GeminiMultimodalClient`, `MediaObservationCache`, `AssetCacheKey`, `CachedObservation`, `MultimodalCallStats`, `to_observations`. Provides genuine Gemini image/video inspection with strict JSON schema output, prompt-injection-resistant framing, `original_timestamp_ms` and `normalized_box` validation, bounded retries, and intrinsic asset-only caching outside `dataset/`.
- `code/agent/creative.py`: `LocalCreativeService` (implementing `CreativeService`), `analyze_copy`, `summarize_video_segments`, `select_inspection_mode`, `recommend_creatives`, `CreativeRecommendation`, `CreativeBrief`.
- `code/agent/experiments.py`: `LocalExperimentService` (implementing `ExperimentService`), `evaluate_quote_feasibility`, `FeasibilityCheck`. Reuses `constraint_terms.quotes` and `ExperimentInput` (`RolloutExecution.experiment_input()`) while keeping future experiment costs separate from the current rollout ledger.
- `docs/creative-and-experiments/`: `requirements.md`, `reference_audit.md`, `coverage_matrix.md`, `phase_5_1_acceptance.md`.

## Verification Evidence

- **Component & Regression Suite**: `PYTHONPATH=code PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q` (6 new Stage 5 component tests in `tests/test_stage5_components.py` + 151 existing Stage 1–4 tests).
- **Live Multimodal Verification** (`analysis/outputs/stage5/live_multimodal_verification.json`, model `gemini-3-flash-preview`):
  - `case_01` (`ad_13`, `media/starbucks/scheduled-pickup-1094349916323568.mp4`, window `0–3000 ms`): `status_first="observed"`, `status_cached="observed"`, `1,074` input tokens, `317` output tokens, `7,912 ms`.
  - `case_02` (`ad_03`, `media/ikea/wall-anchoring-family-safety-1471885648118788-preview-1642332730796213.jpg`): `status="observed"`, `1,272` input tokens, `452` output tokens, `6,421 ms`.
  - Cache metrics: `hits=1`, `misses=2`.
- **Dataset Integrity**: `PYTHONDONTWRITEBYTECODE=1 python3 analysis/scripts/consolidate_knowledge.py --verify-rebuild` verified all 131 release file hashes and reproduced analytical JSONs byte-for-byte.

## Deferred to Phase 5.2

- Wiring `LocalCreativeService` and `LocalExperimentService` into the Stage 3 runtime, dynamic tool registry, `output.csv` JSON serialization, and Stage 4 optimizer creative-gate revalidation.
- End-to-end 37-worked validation, 500-scored routing/capability sweep, authentic execution traces, and final usage report.
