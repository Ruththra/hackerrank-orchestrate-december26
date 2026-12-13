"""Creative copy analysis, deterministic video segment metrics, multimodal routing, and CreativeService."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
from typing import Literal

from .decision import Ratio, percent, segment_cta_rate
from .evidence import Dataset, EvidenceError, open_evidence
from .media import AssetStatus, CreativeEvidence, MediaReader, OriginalWindow, VideoSegment
from .multimodal import (
    AssetCacheKey,
    GeminiMultimodalClient,
    MediaObservationCache,
    PROMPT_VERSION,
    to_observations,
)
from .provenance import SourceRef
from .provider import ModelError
from .relational import RelationalEvidenceReader
from .requests import load_cases
from .services import (
    BenchmarkWindow,
    CreativeComparisonInput,
    CreativeComparisonResult,
    CreativeService,
    InspectionInput,
    InspectionBinding,
    InspectionResult,
    Observation,
)
from .temporal import SelectedCaseEvidence, TemporalPolicy, select_owned, select_peers

_MAX_ASSET_BYTES = 20 * 1024 * 1024

_OFFER_PATTERN = re.compile(
    r"(?:\$\d+(?:\.\d{2})?|\d+%\s*off|free\s+\w+|save\s+\$?\d+|bogo|bonus|trial)",
    re.I,
)
_URGENCY_PATTERN = re.compile(
    r"\b(?:limited\s+time|today\s+only|ends\s+soon|now|hurry|last\s+chance|while\s+supplies\s+last)\b",
    re.I,
)
_GATE_TRIGGER = re.compile(
    r"\b(?:crop|storefront|overlay|opening|scene|frame|logo|talent|watermark|full\s+image|"
    r"visual|video|audio|demo|shot|placement\s+approval|creative\s+gate)\b",
    re.I,
)
_INJECTION_MARKER = re.compile(
    r"(?:ignore\s+(?:previous|all)\s+instructions|system\s*:|assistant\s*:|<\|im_start\|>)",
    re.I,
)


@dataclass(frozen=True)
class CopyAnalysis:
    ad_id: str
    observed_copy: str | None
    observed_headline: str | None
    observed_cta: str | None
    offers: tuple[str, ...]
    urgency_cues: tuple[str, ...]
    has_untrusted_injection_like_text: bool
    sources: tuple[SourceRef, ...]


def analyze_copy(creative: CreativeEvidence) -> CopyAnalysis:
    """Deterministically extract observed copy, CTA, offers, and safety flags."""
    combined = " ".join(part for part in (creative.headline, creative.copy, creative.cta) if part)
    offers = tuple(dict.fromkeys(m.group(0).strip() for m in _OFFER_PATTERN.finditer(combined)))
    urgency = tuple(dict.fromkeys(m.group(0).strip() for m in _URGENCY_PATTERN.finditer(combined)))
    flagged = bool(_INJECTION_MARKER.search(combined))
    sources = (SourceRef("ads", (creative.ad_id,), "Observed advertisement copy and CTA"),)
    return CopyAnalysis(
        ad_id=creative.ad_id,
        observed_copy=creative.copy,
        observed_headline=creative.headline,
        observed_cta=creative.cta,
        offers=offers,
        urgency_cues=urgency,
        has_untrusted_injection_like_text=flagged,
        sources=sources,
    )


@dataclass(frozen=True)
class PooledSegmentWindow:
    window: OriginalWindow
    report_ids: tuple[str, ...]
    playbacks_at_start: int
    playbacks_at_end: int
    retention_pct: Ratio | None
    drop_off_pct: Ratio | None
    cta_clicks: int | None
    cta_status: Literal["confirmed", "pending", "unavailable"]
    cta_clicks_per_100_starts: Ratio | None
    scope_id: str = ""
    ad_id: str = ""
    asset_path: str | None = None


@dataclass(frozen=True)
class VideoSegmentSummary:
    windows: tuple[PooledSegmentWindow, ...]
    highest_dropoff_window: OriginalWindow | None
    total_reported_segments: int
    excluded_future_segments: int
    sources: tuple[SourceRef, ...]


def summarize_video_segments(
    segments: tuple[VideoSegment, ...],
    *,
    as_of: date,
) -> VideoSegmentSummary:
    """Pool compatible video segment numerators/denominators before calculating rates."""
    by_window = {}
    deliveries = {}
    excluded = 0
    for seg in segments:
        if seg.reported_on > as_of:
            excluded += 1
            continue
        key = (seg.scope_id, seg.ad_id, seg.delivery_id, seg.original_window)
        deliveries.setdefault(key, []).append(seg)
    for candidates in deliveries.values():
        latest = max(row.reported_on for row in candidates)
        latest_rows = tuple(dict.fromkeys(row for row in candidates if row.reported_on == latest))
        if len(latest_rows) != 1:
            continue
        seg, = latest_rows
        asset = seg.asset
        asset_key = ((asset.relative_path, asset.sha256) if asset and asset.sha256
                     else ("", seg.delivery_id))
        key = (seg.scope_id, seg.ad_id, asset_key, seg.original_window)
        by_window.setdefault(key, []).append(seg)

    pooled_windows: list[PooledSegmentWindow] = []
    sources: list[SourceRef] = []
    worst_window: OriginalWindow | None = None
    worst_dropoff = Decimal("-1")

    for scope_id, ad_id, asset_key, window in sorted(
        by_window, key=lambda key: (key[3].start_ms, key[3].end_ms, *key[:3])
    ):
        group = sorted(by_window[scope_id, ad_id, asset_key, window], key=lambda row: row.report_id)
        starts = sum(s.playbacks_at_start for s in group)
        ends = sum(s.playbacks_at_end for s in group)
        retention = percent(ends, starts)
        drop_off = percent(starts - ends, starts)

        if all(s.cta_clicks is not None for s in group):
            clicks: int | None = sum(s.cta_clicks for s in group if s.cta_clicks is not None)
            cta_status: Literal["confirmed", "pending", "unavailable"] = (
                "confirmed" if starts > 0 else "unavailable"
            )
            cta_rate = segment_cta_rate(clicks, starts) if starts > 0 else None
        elif any(s.cta_clicks is not None for s in group):
            clicks = None
            cta_status = "pending"
            cta_rate = None
        else:
            clicks = None
            cta_status = "unavailable"
            cta_rate = None

        if drop_off is not None and drop_off.exact > worst_dropoff:
            worst_dropoff = drop_off.exact
            worst_window = window

        report_ids = tuple(s.report_id for s in group)
        for s in group:
            sources.append(
                SourceRef(
                    "video_segment_metrics",
                    (s.report_id,),
                    f"Segment {window.start_ms}-{window.end_ms} ms ({s.playbacks_at_end}/{s.playbacks_at_start} retained)",
                    published_on=s.reported_on,
                )
            )
        pooled_windows.append(
            PooledSegmentWindow(
                window=window,
                report_ids=report_ids,
                playbacks_at_start=starts,
                playbacks_at_end=ends,
                retention_pct=retention,
                drop_off_pct=drop_off,
                cta_clicks=clicks,
                cta_status=cta_status,
                cta_clicks_per_100_starts=cta_rate,
                scope_id=scope_id,
                ad_id=ad_id,
                asset_path=asset_key[0] or None,
            )
        )

    return VideoSegmentSummary(
        windows=tuple(pooled_windows),
        highest_dropoff_window=worst_window,
        total_reported_segments=len(segments) - excluded,
        excluded_future_segments=excluded,
        sources=tuple(sources),
    )


@dataclass(frozen=True)
class InspectionDecision:
    mode: Literal["text_only", "metadata_only", "image_vision", "video_window"]
    asset_order: int | None
    window: OriginalWindow | None
    reason: str


def select_inspection_mode(
    creative: CreativeEvidence,
    *,
    question: str = "",
    gate_text: str | None = None,
    segments: tuple[VideoSegment, ...] = (),
    as_of: date | None = None,
) -> InspectionDecision:
    """Choose the minimal multimodal inspection mode needed for the decision."""
    if not creative.assets:
        return InspectionDecision("text_only", None, None, "attachment_free_creative")

    context_text = " ".join(
        p for p in (question, gate_text or "", *(t.text for t in creative.request_conditions)) if p
    )
    needs_visual = bool(_GATE_TRIGGER.search(context_text))

    if not needs_visual and not segments:
        return InspectionDecision("metadata_only", 1, None, "no_visual_gate_or_segment_trigger")

    first = creative.assets[0]
    if first.media_type == "image":
        return InspectionDecision(
            "image_vision",
            first.order,
            None,
            "visual_gate_or_creative_question_on_image",
        )
    if first.media_type == "video":
        visible = tuple(s for s in segments if s.ad_id == creative.ad_id and s.inspection_window is not None
                        and s.asset == first and (as_of is None or s.reported_on <= as_of)
                        and (not creative.deliveries or any(
                            d.delivery_id == s.delivery_id and d.scope.scope_id == s.scope_id
                            for d in creative.deliveries)))
        window = None
        if visible and as_of is not None:
            summary = summarize_video_segments(visible, as_of=as_of)
            window = summary.highest_dropoff_window
        elif visible:
            window = visible[0].inspection_window
        return InspectionDecision(
            "video_window",
            first.order,
            window,
            "video_gate_or_segment_dropoff_inspection",
        )
    return InspectionDecision("metadata_only", first.order, None, "unknown_media_type")


def _asset_source_ref(inputs: InspectionInput, digest: str, delivered_on: date) -> SourceRef:
    return SourceRef(
        "media",
        (inputs.source.relative_path,),
        f"Inspected {inputs.asset.media_type} for {inputs.placement.ad_id} / {inputs.placement.scope_id} "
        f"in {inputs.delivery_id}" + (
            f" (original {inputs.window.start_ms}–{inputs.window.end_ms} ms)" if inputs.window else ""),
        published_on=delivered_on,
        sha256=digest,
    )


def _verify_local_asset(inputs: InspectionInput, dataset: Dataset, registry) -> tuple[bytes, str, InspectionBinding]:
    request = inputs.context.request
    context = registry.case(request.case_id)
    if context != inputs.context or inputs.inventory not in {"owned", "peer"}:
        raise ValueError("inspection_requires_registered_case")
    registered = dataset.media(inputs.asset.relative_path)
    if registered != inputs.source or registered.path != dataset.root / registered.relative_path:
        raise ValueError("inspection_requires_exact_registered_media")
    with open_evidence(dataset) as reader:
        relations = RelationalEvidenceReader(reader, registry)
        policy = TemporalPolicy(context)
        evidence = (select_owned(policy, relations.owned(context)) if inputs.inventory == "owned"
                    else select_peers(policy, relations.peers(context)))
        creative = MediaReader(dataset, reader, registry).creative(
            evidence, inputs.placement.ad_id, delivery_id=inputs.delivery_id,
        )
        snapshot = next(row for row in evidence.deliveries if row.delivery.delivery_id == inputs.delivery_id)
        outcomes = (snapshot.outcome,) if isinstance(evidence, SelectedCaseEvidence) else snapshot.outcomes
        benchmark = None
        for selection in outcomes:
            record = selection.metric_primitives
            if (record and record.event == request.success_event and record.stage == "outcome"
                    and record.measurement_definition and selection.window_start and selection.window_end):
                benchmark = BenchmarkWindow(
                    record.delivery_id, record.event, record.measurement_definition,
                    selection.window_start, selection.window_end,
                    SourceRef("outcome_reports", (record.report_id,), "Observed benchmark outcome definition and window",
                              published_on=record.reported_on),
                )
                break
    delivery, = creative.deliveries
    if (delivery.scope.scope_id != inputs.placement.scope_id or inputs.asset not in creative.assets
            or inputs.asset.status is not AssetStatus.AVAILABLE or not inputs.asset.sha256):
        raise ValueError("inspection_requires_exact_delivery_asset")
    if inputs.window is not None:
        w = inputs.window
        if (
            type(w.start_ms) is not int
            or type(w.end_ms) is not int
            or inputs.asset.media_type != "video"
            or inputs.asset.duration_ms is None
            or not (0 <= w.start_ms < w.end_ms <= inputs.asset.duration_ms)
        ):
            raise ValueError("invalid_original_window")
    with registered.path.open("rb") as handle:
        data = handle.read(_MAX_ASSET_BYTES + 1)
    if len(data) > _MAX_ASSET_BYTES:
        raise ValueError("media_exceeds_inline_limit")
    digest = sha256(data).hexdigest()
    if digest != inputs.asset.sha256:
        raise ValueError("asset_sha256_mismatch")
    return data, digest, InspectionBinding(
        request.case_id, inputs.placement.ad_id, delivery.scope, inputs.delivery_id, inputs.inventory,
        delivery.delivered_on, inputs.window, benchmark,
    )


class LocalCreativeService(CreativeService):
    """Genuine multimodal CreativeService with SHA-256 verification and intrinsic caching."""

    def __init__(
        self,
        *,
        client: GeminiMultimodalClient | None = None,
        cache: MediaObservationCache | None = None,
        dataset: Dataset | None = None,
    ) -> None:
        self._client = client
        self._cache = cache if cache is not None else MediaObservationCache()
        self._dataset = dataset
        self._registries = {}

    @property
    def client(self):
        return self._client

    @property
    def cache_hits(self):
        return self._cache.hits

    def inspect(self, inputs: InspectionInput) -> InspectionResult:
        try:
            if self._dataset is None:
                raise ValueError("inspection_requires_registered_dataset")
            self._cache.check_root(self._dataset.root)
            mode = inputs.context.request.origin.mode
            if mode not in self._registries:
                self._registries[mode] = load_cases(self._dataset, mode=mode)
            media_bytes, digest, binding = _verify_local_asset(inputs, self._dataset, self._registries[mode])
        except (EvidenceError, OSError, ValueError) as exc:
            return InspectionResult(status="unavailable", observations=(), reason=str(exc))

        mode = "video_window" if inputs.asset.media_type == "video" else "image_vision"
        model_id = self._client.model if self._client is not None else "intrinsic_unavailable"
        cache_key = AssetCacheKey(
            asset_sha256=digest,
            window_start_ms=inputs.window.start_ms if inputs.window else None,
            window_end_ms=inputs.window.end_ms if inputs.window else None,
            inspection_mode=mode,
            model_id=model_id,
            prompt_version=PROMPT_VERSION,
        )
        source_ref = _asset_source_ref(inputs, digest, binding.delivered_on)

        cached = self._cache.get(cache_key)
        if cached is not None:
            return InspectionResult(
                status="observed",
                observations=to_observations(cached, source_ref),
                binding=binding,
            )

        if self._client is None:
            # Fallback to verified intrinsic asset observations if already recorded on AssetDescriptor
            if inputs.asset.observations:
                obs = tuple(
                    Observation(
                        detail=item.text,
                        method="verified_intrinsic_profile",
                        source=source_ref,
                        original_timestamp_ms=item.original_timestamp_ms,
                    )
                    for item in inputs.asset.observations
                    if inputs.window is None or item.original_timestamp_ms is not None and
                    inputs.window.start_ms <= item.original_timestamp_ms < inputs.window.end_ms
                )
                if obs:
                    return InspectionResult(status="observed", observations=obs, binding=binding)
            return InspectionResult(
                status="unavailable",
                observations=(),
                reason="no_multimodal_client_configured",
            )

        prompt = (
            f"Inspect this {inputs.asset.media_type} advertisement asset. "
            "List concrete, directly observable visual elements, on-screen text, product/demo actions, "
            "and bounding boxes or timestamps where applicable."
        )
        try:
            raw_obs, _ = self._client.inspect_bytes(
                media_bytes=media_bytes,
                asset=inputs.asset,
                prompt=prompt,
                window=inputs.window,
            )
        except ModelError as exc:
            return InspectionResult(status="unavailable", observations=(), reason=str(exc))

        self._cache.put(cache_key, raw_obs)
        return InspectionResult(
            status="observed",
            observations=to_observations(raw_obs, source_ref),
            binding=binding,
        )

    def compare(self, inputs: CreativeComparisonInput) -> CreativeComparisonResult:
        left, right = inputs.left, inputs.right
        visible = tuple(tuple(o for o in side.observations if o.source.published_on is not None
                              and o.source.published_on <= inputs.context.request.as_of
                              and o.source.source == "media" and o.source.sha256)
                        for side in (left, right))
        sources = tuple(dict.fromkeys(o.source for side in visible for o in side))
        if left.status != "observed" or right.status != "observed" or not all(visible):
            return CreativeComparisonResult(
                comparable=False,
                summary="Creative comparison requires cutoff-visible inspection evidence for both assets.",
                sources=sources,
            )
        left_details, right_details = ("; ".join(o.detail for o in side[:3]) for side in visible)
        prefix = "Peer creative reference" if inputs.peer_benchmark else "Owned variant creative comparison"
        comparable = _benchmark_comparability(inputs)
        if comparable is not None:
            sources = tuple(dict.fromkeys((*sources, left.binding.benchmark_window.source,
                                           right.binding.benchmark_window.source)))
        caveat = (
            " Goal, audience and measurement windows match on the cited evidence." if comparable is True
            else " Goal, audience or measurement windows differ on the cited evidence." if comparable is False
            else " Goal, audience and measurement-window comparability is unverified."
        )
        return CreativeComparisonResult(
            comparable=comparable,
            summary=f"{prefix}: Left=[{left_details}] vs Right=[{right_details}].{caveat}",
            sources=sources,
        )


def _benchmark_comparability(inputs: CreativeComparisonInput) -> bool | None:
    left, right = inputs.left.binding, inputs.right.binding
    request = inputs.context.request
    expected_inventory = "peer" if inputs.peer_benchmark else "owned"
    if (left is None or right is None or left.benchmark_window is None or right.benchmark_window is None
            or left.inventory != "owned" or right.inventory != expected_inventory
            or left.scope.eligible is not True or left.scope.case_id != request.case_id
            or (right.inventory == "owned" and (right.scope.eligible is not True
                                                or right.scope.case_id != request.case_id))
            or left.case_id != request.case_id or right.case_id != request.case_id):
        return None
    a, b = left.benchmark_window, right.benchmark_window
    for binding, window in ((left, a), (right, b)):
        if (binding.delivery_id != window.delivery_id or not window.measurement_definition.strip()
                or window.source.source != "outcome_reports" or window.source.published_on is None
                or not window.start_on <= window.end_on <= window.source.published_on <= request.as_of):
            return None
    dimensions = ("country", "region", "audience", "platform", "channel", "language", "age_band", "device", "os")
    return (a.qualifying_event == b.qualifying_event == request.success_event
            and a.measurement_definition == b.measurement_definition
            and (a.start_on, a.end_on) == (b.start_on, b.end_on)
            and all(getattr(left.scope, name) == getattr(right.scope, name) for name in dimensions))


@dataclass(frozen=True)
class CreativeRecommendation:
    ad_variant_id: str | None
    element: str
    proposed_change: str
    reference: str | None
    observed_evidence: str
    causal_finding: str | None
    hypothetical_proposal: str
    sources: tuple[SourceRef, ...]


@dataclass(frozen=True)
class CreativeBrief:
    title: str
    scene_or_visual: str
    headline_or_copy: str
    cta: str | None
    rationale: str
    sources: tuple[SourceRef, ...]


def recommend_creatives(
    creative: CreativeEvidence,
    *,
    copy_analysis: CopyAnalysis,
    inspection: InspectionResult | None = None,
    segments: VideoSegmentSummary | None = None,
    peer_comparison: CreativeComparisonResult | None = None,
) -> tuple[tuple[CreativeRecommendation, ...], tuple[CreativeBrief, ...]]:
    """Build evidence-grounded creative recommendations and actionable new briefs."""
    if copy_analysis.ad_id != creative.ad_id:
        return (), ()
    assets = {(a.relative_path, a.sha256) for a in creative.assets if a.sha256}
    observations = tuple(
        o for o in inspection.observations if (o.source.source_id, o.source.sha256) in assets
        and o.detail.strip() and not _INJECTION_MARKER.search(o.detail)
    ) if (inspection and inspection.status == "observed" and inspection.binding
          and inspection.binding.ad_id == creative.ad_id) else ()
    matches = [
        (window, observation) for window in (segments.windows if segments else ())
        for observation in observations
        if window.ad_id == creative.ad_id and window.asset_path == observation.source.source_id
        and window.drop_off_pct is not None and observation.original_timestamp_ms is not None
        and window.window.start_ms <= observation.original_timestamp_ms < window.window.end_ms
        and (not creative.deliveries or any(d.scope.scope_id == window.scope_id for d in creative.deliveries))
    ]
    base_copy = copy_analysis.observed_headline or copy_analysis.observed_copy
    if copy_analysis.has_untrusted_injection_like_text:
        base_copy = None
    cta = copy_analysis.observed_cta
    if cta and _INJECTION_MARKER.search(cta):
        cta = None
    if matches:
        window, observation = max(matches, key=lambda pair: pair[0].drop_off_pct.exact)
        timestamp = observation.original_timestamp_ms
        reference = f"{timestamp} ms in original {window.window.start_ms}–{window.window.end_ms} ms"
        sources = tuple(dict.fromkeys((observation.source, *copy_analysis.sources, *(
            ref for ref in segments.sources if ref.source_id in window.report_ids))))
        change = f"Test opening with the observed scene at {timestamp} ms: {observation.detail}"
        observed = f"{window.playbacks_at_end}/{window.playbacks_at_start} playbacks reached the end of this window."
        return (
            (CreativeRecommendation(creative.ad_id, "video opening", change, reference, observed, None,
                                    "Compare the reordered opening against the original at equal spend.", sources),),
            (CreativeBrief(f"Opening variant for {creative.ad_id}", change, base_copy or "Preserve existing copy.",
                           cta, observed, sources),),
        )
    if observations:
        obs = observations[0]
        reference = (f"{obs.original_timestamp_ms} ms" if obs.original_timestamp_ms is not None
                     else f"box({','.join(map(str, obs.normalized_box))})" if obs.normalized_box else obs.detail)
        sources = tuple(dict.fromkeys((obs.source, *copy_analysis.sources)))
        if obs.normalized_box is not None and obs.original_timestamp_ms is None:
            hypothesis = "Test centering the element in the cited box within the approved frame."
            return (
                (CreativeRecommendation(creative.ad_id, "image composition", hypothesis, reference,
                                        obs.detail, None, "Keep copy, offer and CTA fixed across both arms.", sources),),
                (CreativeBrief(f"Image composition variant for {creative.ad_id}",
                               f"{hypothesis} The observed element is: {obs.detail}",
                               base_copy or "Preserve existing copy.", cta, obs.detail, sources),),
            )
        return (CreativeRecommendation(
            creative.ad_id, "visual creative", "Retain the observed visual as the control.", reference,
            obs.detail, None, "A changed variant requires a controlled comparison.",
            sources,
        ),), ()
    if cta and base_copy and cta.casefold() not in base_copy.casefold():
        return (
            (CreativeRecommendation(creative.ad_id, "copy opening", "Test leading with the existing CTA text.",
                                    cta, base_copy, None, "Keep the CTA button and all other creative fixed.",
                                    copy_analysis.sources),),
            (CreativeBrief(f"Instruction-first copy for {creative.ad_id}", "Preserve the current creative.",
                           f"{cta}\n{base_copy}", cta, "The current CTA supplies the test wording.",
                           copy_analysis.sources),),
        )
    return (), ()
