"""Case-bound relational evidence through the run's existing read-only reader."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from sqlite3 import Row
from typing import ClassVar, Literal, TypeVar, overload

from .evidence import Database, EvidenceError, EvidenceErrorCode, EvidenceReader
from .requests import CaseContext, CaseRegistry


@dataclass(frozen=True)
class ScopeEvidence:
    database: ClassVar[Database] = Database.CASE_SCOPES
    scope_id: str
    case_id: str | None
    country: str
    region: str | None
    audience: str
    platform: str
    channel: str
    device: str | None
    os: str | None
    language: str | None
    age_band: str | None
    eligible: bool | None
    max_spend_usd: Decimal | None


@dataclass(frozen=True)
class AdEvidence:
    database: ClassVar[Database] = Database.ADS
    ad_id: str
    campaign_id: str
    ad_source: str
    brand: str
    ad_copy: str | None
    cta: str | None
    media_path: str


@dataclass(frozen=True)
class OutcomeCandidate:
    database: ClassVar[Database] = Database.OUTCOME_REPORTS
    report_id: str
    delivery_id: str
    event: str
    stage: str
    count: int | None
    reported_on: date
    settles_on: date | None
    measurement_definition: str | None


@dataclass(frozen=True)
class SecondaryCandidate:
    database: ClassVar[Database] = Database.SECONDARY_REPORTS
    report_id: str
    delivery_id: str
    metric: str
    numerator: int | None
    denominator: int | None
    window_days: int
    reported_on: date
    settles_on: date | None


@dataclass(frozen=True)
class DeliveryPrimitives:
    database: ClassVar[Database] = Database.DELIVERY_REPORT
    delivery_id: str
    scope_id: str
    ad_id: str
    delivery_date: date
    impressions: int
    clicks: int
    interactions: int | None
    video_starts: int | None
    spend_usd: Decimal


@dataclass(frozen=True)
class DeliveryEvidence(DeliveryPrimitives):
    outcome_candidates: tuple[OutcomeCandidate, ...]
    secondary_candidates: tuple[SecondaryCandidate, ...]


@dataclass(frozen=True)
class CaseRelationalEvidence:
    context: CaseContext
    scopes: tuple[ScopeEvidence, ...]
    ads: tuple[AdEvidence, ...]
    deliveries: tuple[DeliveryEvidence, ...]


@dataclass(frozen=True)
class PeerEvidence:
    """Contextual candidates whose goal, audience and window comparability is unassessed."""

    comparison_status: ClassVar[str] = "unassessed"
    context: CaseContext
    scopes: tuple[ScopeEvidence, ...]
    ads: tuple[AdEvidence, ...]
    deliveries: tuple[DeliveryEvidence, ...]


_SCOPE_COLUMNS = """
s.scope_id, s.case_id, s.country, s.region, s.audience, s.platform,
s.channel, s.device, s.os, s.language, s.age_band, s.eligible, s.max_spend_usd
"""
_CASE_SCOPES = f"""
SELECT {_SCOPE_COLUMNS}
FROM case_scopes.case_scopes s
WHERE s.case_id COLLATE BINARY = :case_id
ORDER BY s.scope_id COLLATE BINARY
"""
_OWNED_ROUTE = """
FROM case_scopes.case_scopes s
JOIN delivery_report.delivery_report d ON d.scope_id COLLATE BINARY = s.scope_id
LEFT JOIN main.ads a ON a.ad_id COLLATE BINARY = d.ad_id
WHERE s.case_id COLLATE BINARY = :case_id AND d.delivery_date <= :cutoff
"""
_PEER_ROUTE = """
FROM main.ads a
JOIN delivery_report.delivery_report d ON d.ad_id COLLATE BINARY = a.ad_id
JOIN case_scopes.case_scopes s ON s.scope_id COLLATE BINARY = d.scope_id
WHERE a.campaign_id COLLATE BINARY = :campaign_id AND a.ad_source COLLATE BINARY = 'peer'
  AND s.case_id IS NULL AND d.delivery_date <= :cutoff
"""
_DELIVERY_COLUMNS = """
d.delivery_id, d.scope_id, d.ad_id, d.delivery_date, d.impressions,
d.clicks, d.interactions, d.video_starts, d.spend_usd, a.ad_id AS catalog_ad_id,
a.campaign_id, a.ad_source, a.brand, a.ad_copy, a.cta, a.media_path
"""
_OWNED_DELIVERIES = f"""
SELECT {_DELIVERY_COLUMNS}
{_OWNED_ROUTE}
ORDER BY d.scope_id COLLATE BINARY, d.delivery_id COLLATE BINARY
"""
_PEER_DELIVERIES = f"""
SELECT {_DELIVERY_COLUMNS}, {_SCOPE_COLUMNS}
{_PEER_ROUTE}
ORDER BY d.scope_id COLLATE BINARY, d.delivery_id COLLATE BINARY
"""
_OUTCOMES = """
SELECT r.report_id, r.delivery_id, r.event, r.stage, r.count,
       r.reported_on, r.settles_on, r.measurement_definition
FROM outcome_reports.outcome_reports r
WHERE r.delivery_id COLLATE BINARY IN (SELECT delivery_id FROM routed)
  AND r.reported_on <= :cutoff
"""
_SECONDARY = """
SELECT r.report_id, r.delivery_id, r.metric, r.numerator, r.denominator,
       r.window_days, r.reported_on, r.settles_on
FROM secondary_reports.secondary_reports r
WHERE r.delivery_id COLLATE BINARY IN (SELECT delivery_id FROM routed)
  AND r.reported_on <= :cutoff
"""
_REPORT_ORDER = "ORDER BY r.delivery_id COLLATE BINARY, r.reported_on, r.report_id COLLATE BINARY"
_OWNED_CTE = f"WITH routed AS (SELECT d.delivery_id {_OWNED_ROUTE})"
_PEER_CTE = f"WITH routed AS (SELECT d.delivery_id {_PEER_ROUTE})"
_OWNED_OUTCOMES = f"""
{_OWNED_CTE} {_OUTCOMES}
AND r.event COLLATE BINARY = :success_event AND r.stage COLLATE BINARY = 'outcome'
{_REPORT_ORDER}
"""
_OWNED_SECONDARY = f"""
{_OWNED_CTE} {_SECONDARY}
AND r.metric COLLATE BINARY = :secondary_metric
{_REPORT_ORDER}
"""
_OWNED_FUNNEL = f"""
WITH routed AS (
    SELECT d.delivery_id {_OWNED_ROUTE}
    AND d.delivery_id COLLATE BINARY = :delivery_id
    AND a.ad_id COLLATE BINARY = :ad_id
    AND a.campaign_id COLLATE BINARY = :campaign_id
    AND a.ad_source COLLATE BINARY = 'campaign'
)
{_OUTCOMES}
{_REPORT_ORDER}
"""
_PEER_OUTCOMES = f"{_PEER_CTE} {_OUTCOMES} {_REPORT_ORDER}"
_PEER_SECONDARY = f"{_PEER_CTE} {_SECONDARY} {_REPORT_ORDER}"

# Once per run, check links that no case query could attribute to its owner.
_ORPHAN_CHECK = """
SELECT 'delivery_report' AS family WHERE EXISTS (
    SELECT 1 FROM delivery_report.delivery_report d
    WHERE NOT EXISTS (
        SELECT 1 FROM case_scopes.case_scopes s WHERE s.scope_id COLLATE BINARY = d.scope_id
    )
)
UNION ALL
SELECT 'outcome_reports' WHERE EXISTS (
    SELECT 1 FROM outcome_reports.outcome_reports r
    WHERE NOT EXISTS (
        SELECT 1 FROM delivery_report.delivery_report d WHERE d.delivery_id COLLATE BINARY = r.delivery_id
    )
)
UNION ALL
SELECT 'secondary_reports' WHERE EXISTS (
    SELECT 1 FROM secondary_reports.secondary_reports r
    WHERE NOT EXISTS (
        SELECT 1 FROM delivery_report.delivery_report d WHERE d.delivery_id COLLATE BINARY = r.delivery_id
    )
)
"""


def _integrity(database: Database, detail: str) -> EvidenceError:
    return EvidenceError(
        EvidenceErrorCode.RELATIONAL_INTEGRITY, detail, source=f"{database.value}.sqlite"
    )


def _day(value: str, database: Database, record_id: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    raise _integrity(database, f"Invalid ISO calendar date on {record_id!r}")


def _usd(
    value: int | float, database: Database, record_id: str, *, round_spend: bool = False
) -> Decimal:
    try:
        usd = Decimal(str(value))
        if usd.is_finite() and usd >= 0:
            return usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if round_spend else usd
    except InvalidOperation:
        pass
    raise _integrity(database, f"Invalid USD amount on {record_id!r}")


@overload
def _count(
    row: Row, database: Database, record_id: str, field: str, *, nullable: Literal[False] = False
) -> int: ...


@overload
def _count(
    row: Row, database: Database, record_id: str, field: str, *, nullable: Literal[True]
) -> int | None: ...


def _count(
    row: Row, database: Database, record_id: str, field: str, *, nullable: bool = False
) -> int | None:
    value = row[field]
    if value is None and nullable:
        return None
    if not isinstance(value, int) or value < 0:
        raise _integrity(database, f"Invalid {field} on {record_id!r}")
    return value


def _scope(row: Row, expected_case: str | None) -> ScopeEvidence:
    scope_id = row["scope_id"]
    eligible = row["eligible"]
    cap = row["max_spend_usd"]
    if row["case_id"] != expected_case or (
        (eligible is not None or cap is not None) if expected_case is None else eligible not in (0, 1)
    ):
        raise _integrity(Database.CASE_SCOPES, f"Invalid ownership or eligibility on {scope_id!r}")
    for field in ("country", "audience", "platform", "channel"):
        value = row[field]
        if not isinstance(value, str) or not value.strip():
            raise _integrity(Database.CASE_SCOPES, f"Invalid {field} on {scope_id!r}")
    return ScopeEvidence(
        scope_id, row["case_id"], row["country"], row["region"], row["audience"], row["platform"],
        row["channel"], row["device"], row["os"], row["language"], row["age_band"],
        bool(eligible) if eligible is not None else None,
        _usd(cap, Database.CASE_SCOPES, scope_id) if cap is not None else None,
    )


def _ad(row: Row, case: CaseContext, expected_source: str) -> AdEvidence:
    ad_id = row["ad_id"]
    if row["catalog_ad_id"] is None:
        raise _integrity(Database.ADS, f"Delivery {row['delivery_id']!r} references missing ad {ad_id!r}")
    if row["campaign_id"] != case.request.campaign_id or row["ad_source"] != expected_source:
        raise _integrity(Database.ADS, f"Delivery {row['delivery_id']!r} has unauthorized ad {ad_id!r}")
    return AdEvidence(
        ad_id, row["campaign_id"], row["ad_source"], row["brand"], row["ad_copy"], row["cta"], row["media_path"]
    )


def _outcome(row: Row, reported_on: date, settles_on: date | None) -> OutcomeCandidate:
    report_id = row["report_id"]
    count = _count(row, Database.OUTCOME_REPORTS, report_id, "count", nullable=True)
    if row["stage"] not in ("outcome", "funnel") or (settles_on is not None and count is not None):
        raise _integrity(Database.OUTCOME_REPORTS, f"Invalid stage or settlement on {report_id!r}")
    return OutcomeCandidate(
        report_id, row["delivery_id"], row["event"], row["stage"], count,
        reported_on, settles_on, row["measurement_definition"],
    )


def _secondary(row: Row, reported_on: date, settles_on: date | None) -> SecondaryCandidate:
    report_id = row["report_id"]
    database = Database.SECONDARY_REPORTS
    numerator = _count(row, database, report_id, "numerator", nullable=True)
    denominator = _count(row, database, report_id, "denominator", nullable=True)
    window_days = _count(row, database, report_id, "window_days")
    if numerator is not None and (denominator is None or numerator > denominator or settles_on is not None):
        raise _integrity(database, f"Invalid numerator, denominator or settlement on {report_id!r}")
    return SecondaryCandidate(
        report_id, row["delivery_id"], row["metric"], numerator, denominator,
        window_days, reported_on, settles_on,
    )


Report = TypeVar("Report", OutcomeCandidate, SecondaryCandidate)


def _reports(
    rows: Sequence[Row],
    database: Database,
    delivery_dates: dict[str, date],
    cutoff: date,
    parse: Callable[[Row, date, date | None], Report],
) -> dict[str, list[Report]]:
    by_delivery: dict[str, list[Report]] = defaultdict(list)
    seen = set()
    for row in rows:
        report_id = row["report_id"]
        delivery_id = row["delivery_id"]
        reported_on = _day(row["reported_on"], database, report_id)
        settles_on = (
            _day(row["settles_on"], database, report_id) if row["settles_on"] is not None else None
        )
        if report_id in seen or delivery_id not in delivery_dates:
            raise _integrity(database, f"Duplicate or unrouted report {report_id!r}")
        if not delivery_dates[delivery_id] <= reported_on <= cutoff:
            raise _integrity(database, f"Invalid reporting chronology on {report_id!r}")
        if settles_on is not None and settles_on < reported_on:
            raise _integrity(database, f"Invalid settlement chronology on {report_id!r}")
        seen.add(report_id)
        by_delivery[delivery_id].append(parse(row, reported_on, settles_on))
    return by_delivery


class RelationalEvidenceReader:
    """Bind one existing evidence reader to one validated run registry."""

    def __init__(self, reader: EvidenceReader, registry: CaseRegistry) -> None:
        self._reader = reader
        self._registry = registry
        orphans = reader.query(_ORPHAN_CHECK)
        if orphans:
            families = ", ".join(row["family"] for row in orphans)
            raise _integrity(
                Database(orphans[0]["family"]), f"Run contains orphaned evidence links in {families}"
            )

    def _validate(self, case: CaseContext) -> None:
        if (
            not isinstance(case, CaseContext)
            or case.request.origin.mode is not self._registry.mode
            or self._registry.case(case.request.case_id) is not case
        ):
            raise EvidenceError(
                EvidenceErrorCode.INVALID_CASE_CONTEXT, "Expected the case context from this run registry"
            )

    def scopes(self, case: CaseContext) -> tuple[ScopeEvidence, ...]:
        """Read the exact case scopes, including ineligible historical scopes."""
        self._validate(case)
        rows = self._reader.query(_CASE_SCOPES, {"case_id": case.request.case_id})
        scopes = tuple(_scope(row, case.request.case_id) for row in rows)
        if len(scopes) != len({scope.scope_id for scope in scopes}):
            raise _integrity(Database.CASE_SCOPES, "Duplicate case scope identities")
        return scopes

    def owned(self, case: CaseContext) -> CaseRelationalEvidence:
        scopes = self.scopes(case)
        params = self._parameters(case)
        rows = self._reader.query(_OWNED_DELIVERIES, params) if scopes else ()
        ads, deliveries = self._observations(
            case, rows, scopes, params, "campaign", _OWNED_OUTCOMES, _OWNED_SECONDARY
        )
        return CaseRelationalEvidence(case, scopes, ads, deliveries)

    def funnel(self, case: CaseContext, delivery: DeliveryPrimitives) -> tuple[OutcomeCandidate, ...]:
        """Read visible funnel and outcome reports for one already bound owned delivery."""
        self._validate(case)
        rows = self._reader.query(_OWNED_FUNNEL, {
            **self._parameters(case), "delivery_id": delivery.delivery_id, "ad_id": delivery.ad_id,
        })
        reports = _reports(rows, Database.OUTCOME_REPORTS, {delivery.delivery_id: delivery.delivery_date},
                           case.request.as_of, _outcome)
        return tuple(reports.get(delivery.delivery_id, ()))

    def peers(self, case: CaseContext) -> PeerEvidence:
        self._validate(case)
        params = self._parameters(case)
        rows = self._reader.query(_PEER_DELIVERIES, params)
        scopes = {}
        for row in rows:
            scope = _scope(row, None)
            if scopes.setdefault(scope.scope_id, scope) != scope:
                raise _integrity(Database.CASE_SCOPES, f"Conflicting peer scope {scope.scope_id!r}")
        scope_records = tuple(scopes.values())
        ads, deliveries = self._observations(
            case, rows, scope_records, params, "peer", _PEER_OUTCOMES, _PEER_SECONDARY
        )
        return PeerEvidence(case, scope_records, ads, deliveries)

    @staticmethod
    def _parameters(case: CaseContext) -> dict[str, str]:
        request = case.request
        return {
            "case_id": request.case_id, "campaign_id": request.campaign_id,
            "cutoff": request.as_of.isoformat(), "success_event": request.success_event,
            "secondary_metric": request.secondary_metric,
        }

    def _observations(
        self,
        case: CaseContext,
        rows: Sequence[Row],
        scopes: tuple[ScopeEvidence, ...],
        params: dict[str, str],
        expected_source: str,
        outcome_query: str,
        secondary_query: str,
    ) -> tuple[tuple[AdEvidence, ...], tuple[DeliveryEvidence, ...]]:
        if not rows:
            return (), ()
        scope_ids = {scope.scope_id for scope in scopes}
        delivery_dates = {}
        ads = {}
        cutoff = case.request.as_of
        for row in rows:
            delivery_id = row["delivery_id"]
            delivery_date = _day(row["delivery_date"], Database.DELIVERY_REPORT, delivery_id)
            if delivery_id in delivery_dates or row["scope_id"] not in scope_ids or delivery_date > cutoff:
                raise _integrity(Database.DELIVERY_REPORT, f"Duplicate or unrouted delivery {delivery_id!r}")
            delivery_dates[delivery_id] = delivery_date
            ad = _ad(row, case, expected_source)
            if ads.setdefault(ad.ad_id, ad) != ad:
                raise _integrity(Database.ADS, f"Conflicting identity for ad {ad.ad_id!r}")

        outcomes = _reports(
            self._reader.query(outcome_query, params), Database.OUTCOME_REPORTS,
            delivery_dates, cutoff, _outcome,
        )
        secondary = _reports(
            self._reader.query(secondary_query, params), Database.SECONDARY_REPORTS,
            delivery_dates, cutoff, _secondary,
        )
        deliveries = tuple(
            DeliveryEvidence(
                delivery_id=row["delivery_id"], scope_id=row["scope_id"], ad_id=row["ad_id"],
                delivery_date=delivery_dates[row["delivery_id"]],
                impressions=_count(row, Database.DELIVERY_REPORT, row["delivery_id"], "impressions"),
                clicks=_count(row, Database.DELIVERY_REPORT, row["delivery_id"], "clicks"),
                interactions=_count(
                    row, Database.DELIVERY_REPORT, row["delivery_id"], "interactions", nullable=True
                ),
                video_starts=_count(
                    row, Database.DELIVERY_REPORT, row["delivery_id"], "video_starts", nullable=True
                ),
                spend_usd=_usd(
                    row["spend_usd"], Database.DELIVERY_REPORT, row["delivery_id"], round_spend=True
                ),
                outcome_candidates=tuple(outcomes.get(row["delivery_id"], ())),
                secondary_candidates=tuple(secondary.get(row["delivery_id"], ())),
            )
            for row in rows
        )
        return tuple(ads[key] for key in sorted(ads)), deliveries
