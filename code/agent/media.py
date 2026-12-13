"""Exact delivered creative descriptors and original-video engagement evidence."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from hashlib import file_digest
import json
from os import fstat
from pathlib import Path, PurePosixPath
import re

from .constraints import ConstraintPacket, LimitVersion
from .constraint_terms import TermSource
from .decision import Ratio, percent, segment_cta_rate
from .evidence import Database, Dataset, EvidenceError, EvidenceErrorCode, EvidenceReader, SourceFile
from .guardrails import request_source
from .relational import AdEvidence, ScopeEvidence, _count, _day, _integrity
from .requests import CaseRegistry
from .temporal import SelectedCaseEvidence, SelectedPeerEvidence


class AssetStatus(StrEnum):
    AVAILABLE = "available"
    MISSING = "missing"
    INVALID = "invalid"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class IntrinsicObservation:
    text: str
    original_timestamp_ms: int | None = None


@dataclass(frozen=True)
class AssetDescriptor:
    ad_id: str
    relative_path: str
    order: int
    media_type: str | None
    status: AssetStatus
    sha256: str | None = None
    width_px: int | None = None
    height_px: int | None = None
    duration_ms: Decimal | None = None
    observations: tuple[IntrinsicObservation, ...] = ()
    metadata_source: str | None = None
    issue: str | None = None


@dataclass(frozen=True)
class CreativeDelivery:
    delivery_id: str
    delivered_on: date
    scope: ScopeEvidence
    dated_clearance_records: tuple[LimitVersion, ...]


@dataclass(frozen=True)
class CreativeEvidence:
    ad_id: str
    campaign_id: str
    ad_source: str
    brand: str
    copy: str | None
    headline: str | None
    cta: str | None
    format: str
    assets: tuple[AssetDescriptor, ...]
    deliveries: tuple[CreativeDelivery, ...]
    request_conditions: tuple[TermSource, ...]
    clearance_issue: str | None = None


@dataclass(frozen=True)
class OriginalWindow:
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class VideoSegment:
    report_id: str
    delivery_id: str
    ad_id: str
    scope_id: str
    reported_on: date
    asset: AssetDescriptor | None
    original_window: OriginalWindow
    inspection_window: OriginalWindow | None
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: int | None
    retention_pct: Ratio | None
    drop_off_pct: Ratio | None
    cta_clicks_per_100_starts: Ratio | None
    issue: str | None


_SEGMENTS = """
SELECT v.* FROM video_segment_metrics.video_segment_metrics v
JOIN delivery_report.delivery_report d ON d.delivery_id = v.delivery_id
JOIN case_scopes.case_scopes s ON s.scope_id = d.scope_id
JOIN main.ads a ON a.ad_id = d.ad_id AND a.ad_source = 'campaign'
WHERE s.case_id = :case_id AND a.campaign_id = :campaign_id
  AND d.delivery_date <= :cutoff AND v.reported_on <= :cutoff
  AND (:delivery_id IS NULL OR d.delivery_id = :delivery_id)
ORDER BY v.delivery_id, v.segment_start_ms, v.segment_end_ms, v.reported_on, v.segment_report_id
"""
_CLEARANCE = re.compile(r"approv|clearance|cleared|exclude|restrict|requires?|eligible|only", re.I)
_REQUEST_CREATIVE_RULE = re.compile(
    r"\b(?:signed placement crop|keep the copy and CTA unchanged|no (?:other asset changes|alternate artwork)"
    r"|storefront image must run in full|placement approval requires|production (?:is locked|rule))\b", re.I
)
_PROFILE_SOURCE = "phase06:asset_observations_and_ffprobe"


class MediaReader:
    """Resolve media only through an exact, cutoff-visible catalog delivery."""

    def __init__(self, dataset: Dataset, reader: EvidenceReader, registry: CaseRegistry) -> None:
        self._dataset = dataset
        self._reader = reader
        self._registry = registry
        with Path(__file__).with_name("media_facts.json").open(encoding="utf-8") as file:
            self._profiles = json.load(file)
        self._hashes = {}

    def _validate(self, evidence: SelectedCaseEvidence | SelectedPeerEvidence) -> None:
        if not isinstance(evidence, (SelectedCaseEvidence, SelectedPeerEvidence)):
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected selected case or peer evidence")
        if self._registry.case(evidence.context.request.case_id) is not evidence.context:
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected this run's case context")

    def _digest(self, source: SourceFile) -> str:
        with source.path.open("rb") as file:
            stat = fstat(file.fileno())
            identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            if identity not in self._hashes:
                digest = file_digest(file, "sha256").hexdigest()
                after = fstat(file.fileno())
                if (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns
                ):
                    raise OSError("Media changed while hashing")
                self._hashes[identity] = digest
            return self._hashes[identity]

    def _assets(self, ad: AdEvidence) -> tuple[AssetDescriptor, ...]:
        result = []
        for order, path in enumerate(ad.media_path.splitlines(), 1):
            suffix = PurePosixPath(path).suffix.lower()
            kind = {"mp4": "video", "jpg": "image", "jpeg": "image"}.get(suffix.lstrip("."))
            args = (ad.ad_id, path, order, kind)
            try:
                source = self._dataset.media(path)
                digest = self._digest(source)
            except EvidenceError as error:
                status = AssetStatus.MISSING if error.code is EvidenceErrorCode.MISSING_SOURCE else AssetStatus.INVALID
                result.append(AssetDescriptor(*args, status, issue=error.code.value))
                continue
            except OSError:
                result.append(AssetDescriptor(*args, AssetStatus.MISSING, issue="inaccessible_source"))
                continue
            known = self._profiles.get(source.relative_path)
            if known is None:
                result.append(AssetDescriptor(*args, AssetStatus.UNVERIFIED, digest, issue="no_verified_profile"))
            elif known[0] != digest:
                result.append(AssetDescriptor(*args, AssetStatus.INVALID, digest, issue="content_hash_mismatch"))
            else:
                _, width, height, duration, observed = known
                observations = (
                    (IntrinsicObservation(observed),) if isinstance(observed, str)
                    else tuple(IntrinsicObservation(text, offset) for offset, text in observed)
                )
                result.append(AssetDescriptor(
                    *args, AssetStatus.AVAILABLE, digest, width, height,
                    Decimal(duration) * 1000 if duration else None, observations, _PROFILE_SOURCE,
                ))
        return tuple(result)

    def creative(
        self, evidence: SelectedCaseEvidence | SelectedPeerEvidence, ad_id: str, *,
        delivery_id: str | None = None, constraints: ConstraintPacket | None = None,
    ) -> CreativeEvidence:
        self._validate(evidence)
        request = evidence.context.request
        owned = isinstance(evidence, SelectedCaseEvidence)
        if constraints is not None and (not owned or constraints.context is not evidence.context):
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Clearance must match owned case evidence")
        ad = next((
            a for a in evidence.ads if a.ad_id == ad_id and a.campaign_id == request.campaign_id
            and a.ad_source == ("campaign" if owned else "peer")
        ), None)
        scopes = {s.scope_id: s for s in evidence.scopes if s.case_id == (request.case_id if owned else None)}
        deliveries = tuple(
            snap.delivery for snap in evidence.deliveries if snap.delivery.ad_id == ad_id
            and snap.delivery.scope_id in scopes and snap.delivery.delivery_date <= request.as_of
            and (delivery_id is None or snap.delivery.delivery_id == delivery_id)
        )
        if ad is None or not deliveries:
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Creative is outside the visible delivery set")
        terms = {}
        if constraints:
            terms = {
                (p.scope.scope_id, p.ad_id): tuple(
                    version for version in p.ad_limit.versions
                    if version.reported_on <= request.as_of and _CLEARANCE.search(version.source.text)
                )
                for p in constraints.placements
            }
        assets = self._assets(ad)
        kinds = {a.media_type for a in assets}
        if not assets:
            format_ = "attachment_free"
        elif None in kinds:
            format_ = "unknown"
        else:
            format_ = next(iter(kinds)) if len(assets) == len(kinds) == 1 else (
                "image_sequence" if kinds == {"image"} else "mixed_attachments"
            )
        return CreativeEvidence(
            ad.ad_id, ad.campaign_id, ad.ad_source, ad.brand, ad.ad_copy, None, ad.cta, format_, assets,
            tuple(CreativeDelivery(d.delivery_id, d.delivery_date, scopes[d.scope_id],
                                   terms.get((d.scope_id, ad_id), ())) for d in deliveries),
            tuple(
                TermSource(request_source(evidence.context), sentence)
                for sentence in re.split(r"(?<=[.!?])\s+", request.question)
                if _REQUEST_CREATIVE_RULE.search(sentence)
            ) if owned else (),
        )

    def inspection_source(
        self, evidence: SelectedCaseEvidence | SelectedPeerEvidence, ad_id: str, order: int, *,
        window: OriginalWindow | None = None, delivery_id: str | None = None,
    ) -> SourceFile:
        """Resolve a local inspection input by identity after validating the original coordinates."""
        creative = self.creative(evidence, ad_id, delivery_id=delivery_id)
        if type(order) is not int or not 1 <= order <= len(creative.assets):
            raise ValueError("Expected the order of an exact registered attachment")
        asset = creative.assets[order - 1]
        if asset.status is not AssetStatus.AVAILABLE:
            raise EvidenceError(EvidenceErrorCode.MISSING_SOURCE, "Attachment is unavailable for inspection")
        if window is not None and (
            not isinstance(window, OriginalWindow) or type(window.start_ms) is not int
            or type(window.end_ms) is not int or asset.duration_ms is None
            or not 0 <= window.start_ms < window.end_ms <= asset.duration_ms
        ):
            raise ValueError("Expected original-video bounds within the verified duration")
        source = self._dataset.media(asset.relative_path)
        try:
            digest = self._digest(source)
        except OSError as error:
            raise EvidenceError(EvidenceErrorCode.INACCESSIBLE_SOURCE, "Attachment could not be reverified") from error
        if digest != asset.sha256:
            raise EvidenceError(EvidenceErrorCode.INVALID_SOURCE_TYPE, "Attachment identity changed during inspection")
        return source

    def segments(
        self, evidence: SelectedCaseEvidence, *, delivery_id: str | None = None,
    ) -> tuple[VideoSegment, ...]:
        self._validate(evidence)
        if not isinstance(evidence, SelectedCaseEvidence):
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected owned evidence for segment metrics")
        request = evidence.context.request
        deliveries = {item.delivery.delivery_id: item.delivery for item in evidence.deliveries}
        if delivery_id is not None and delivery_id not in deliveries:
            raise EvidenceError(EvidenceErrorCode.INVALID_CASE_CONTEXT, "Delivery is outside the visible case")
        rows = self._reader.query(_SEGMENTS, {
            "case_id": request.case_id, "campaign_id": request.campaign_id,
            "cutoff": request.as_of.isoformat(), "delivery_id": delivery_id,
        })
        by_ad = {}
        result = []
        for row in rows:
            d = deliveries.get(row["delivery_id"])
            if d is None:
                raise _integrity(Database.VIDEO_SEGMENT_METRICS, "Segment references missing owned delivery")
            if d.ad_id not in by_ad:
                ad = next((a for a in evidence.ads if a.ad_id == d.ad_id), None)
                if ad is None:
                    raise _integrity(Database.VIDEO_SEGMENT_METRICS, "Segment references missing owned ad")
                by_ad[d.ad_id] = self._assets(ad)
            assets = by_ad[d.ad_id]
            asset = assets[0] if len(assets) == 1 and assets[0].media_type == "video" else None
            result.append(_segment(row, d.ad_id, d.scope_id, d.delivery_date, asset))
        return tuple(result)


def _segment(row, ad_id: str, scope_id: str, delivery_date: date, asset: AssetDescriptor | None) -> VideoSegment:
    database = Database.VIDEO_SEGMENT_METRICS
    identifier = row["segment_report_id"]
    start, end, starts, ends = (
        _count(row, database, identifier, column) for column in
        ("segment_start_ms", "segment_end_ms", "playbacks_at_start", "playbacks_at_end")
    )
    clicks = _count(row, database, identifier, "cta_clicks", nullable=True)
    reported = _day(row["reported_on"], database, identifier)
    if start >= end or ends > starts or reported < delivery_date:
        raise _integrity(database, "Invalid video segment bounds, counts, or publication")
    inspection = None
    if asset is None:
        issue = "served_video_identity_unresolved"
    elif asset.status is not AssetStatus.AVAILABLE or asset.duration_ms is None:
        issue = "verified_video_duration_unavailable"
    elif end > asset.duration_ms:
        issue = "published_interval_exceeds_video_duration"
    else:
        issue = None
        inspection = OriginalWindow(start, end)
    return VideoSegment(
        identifier, row["delivery_id"], ad_id, scope_id, reported, asset, OriginalWindow(start, end), inspection,
        starts, ends, clicks, percent(ends, starts), percent(starts - ends, starts),
        segment_cta_rate(clicks, starts) if clicks is not None else None, issue,
    )
