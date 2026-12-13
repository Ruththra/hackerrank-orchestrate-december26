"""Pure historical metric calculations over selected case evidence."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
from enum import StrEnum
from fractions import Fraction
from types import MappingProxyType

from .finances import FinancialBasis, FinancialResolution, FinancialTerms, resolve_financial_terms
from .relational import OutcomeCandidate, SecondaryCandidate
from .requests import CaseContext, Objective, SecondaryOperator
from .temporal import Availability, DeliverySnapshots, SelectedCaseEvidence

Number = int | Decimal


def _number(value: Number, *, nonnegative: bool = False) -> Decimal:
    if type(value) is int:
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Expected a finite Decimal or integer")
    if nonnegative and value < 0:
        raise ValueError("Expected a nonnegative amount")
    return value


def _count(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative integer count")
    return value


def _decimal(value: Fraction, *, exact: bool = False) -> Decimal:
    # The exact path is used for terminating fractions built from decimal money.
    precision = max(50, len(str(abs(value.numerator))) + value.denominator.bit_length()) if exact else 50
    with localcontext(Context(prec=precision)):
        return Decimal(value.numerator) / Decimal(value.denominator)


@dataclass(frozen=True)
class Ratio:
    numerator: Number
    denominator: Number

    def __post_init__(self) -> None:
        _number(self.numerator)
        if _number(self.denominator) <= 0:
            raise ValueError("Ratio denominator must be positive")

    @property
    def exact(self) -> Fraction:
        return Fraction(self.numerator) / Fraction(self.denominator)

    @property
    def value(self) -> Decimal:
        return _decimal(self.exact)


def divide(numerator: Number | None, denominator: Number | None) -> Ratio | None:
    if numerator is not None:
        _number(numerator)
    if denominator is not None:
        _number(denominator, nonnegative=True)
    return Ratio(numerator, denominator) if numerator is not None and denominator else None


def percent(numerator: int | None, denominator: int | None) -> Ratio | None:
    if numerator is not None:
        _count(numerator)
    if denominator is not None:
        _count(denominator)
    return divide(100 * numerator if numerator is not None else None, denominator)


def sum_money(amounts: Sequence[Decimal]) -> Decimal:
    return _decimal(sum((Fraction(_number(value, nonnegative=True)) for value in amounts), Fraction()), exact=True)


def sum_counts(counts: Sequence[int]) -> int:
    return sum(_count(value) for value in counts)


def present(value: Number | Ratio | Fraction | None) -> Decimal | None:
    """Round the exact input to hundredths with half-even ties."""
    if value is None:
        return None
    exact = value.exact if isinstance(value, Ratio) else value if isinstance(value, Fraction) else Fraction(_number(value))
    cents = round(exact * 100)
    return Decimal((int(cents < 0), tuple(int(digit) for digit in str(abs(cents))), -2))


def remaining_budget(budget: Decimal, allocations: Sequence[Decimal]) -> Decimal:
    return _decimal(Fraction(_number(budget, nonnegative=True)) - Fraction(sum_money(allocations)), exact=True)


def event_bound(threshold_pct: Decimal, denominator: int, operator: SecondaryOperator) -> int:
    limit = _number(threshold_pct, nonnegative=True)
    if limit > 100 or not isinstance(operator, SecondaryOperator):
        raise ValueError("Expected a percentage threshold and released inclusive operator")
    allowed = Fraction(limit) * _count(denominator) / 100
    if operator is SecondaryOperator.AT_MOST:
        return allowed.numerator // allowed.denominator
    return -(-allowed.numerator // allowed.denominator)


def funnel_conversion(entered: int, converted: int, *, evidence_ref: str) -> Ratio | None:
    if not evidence_ref or _count(converted) > _count(entered):
        raise ValueError("Funnel conversion needs a supported nested cohort and valid counts")
    return percent(converted, entered)


def segment_cta_rate(clicks: int, starts: int) -> Ratio | None:
    return percent(clicks, starts)


@dataclass(frozen=True)
class Contribution:
    unit_margin: Decimal
    gross: Decimal
    net: Decimal
    per_media_dollar: Ratio | None
    one_reversal_delta: Decimal


def contribution(outcomes: int, spend: Decimal, terms: FinancialTerms) -> Contribution:
    units = _count(outcomes)
    media = Fraction(_number(spend, nonnegative=True))
    if terms.basis is FinancialBasis.RESERVATION_ONLY:
        raise ValueError("Reservation economics do not establish historical contribution")
    if terms.basis is FinancialBasis.BEFORE_INCENTIVE and terms.incentive is None:
        raise ValueError("The separate incentive is required")
    if terms.basis is FinancialBasis.NET_OF_OFFER_CREDITS and terms.incentive not in (None, Decimal(0)):
        raise ValueError("Offer credits are already included in the contribution basis")
    value = Fraction(terms.unit_value)
    # Structured unit contribution has a documented optional additional charge.
    # An omitted charge stays absent in FinancialTerms.
    margin = value - Fraction(terms.incentive if terms.incentive is not None else 0)
    net = _decimal(units * margin - media, exact=True)
    return Contribution(
        _decimal(margin, exact=True), _decimal(units * value, exact=True), net,
        divide(net, spend), _decimal(-margin, exact=True),
    )


class MetricState(StrEnum):
    AVAILABLE = "available"
    PARTIAL = "partial"
    MISSING = "missing"
    PENDING = "pending"
    PROVISIONAL = "provisional"
    INCOMPATIBLE = "incompatible"
    UNDEFINED = "undefined"
    UNRESOLVED_FINANCIAL = "unresolved_financial"


@dataclass(frozen=True)
class ExcludedEvidence:
    delivery_id: str
    reason: str
    report_id: str | None = None
    raw_report: OutcomeCandidate | SecondaryCandidate | None = None


@dataclass(frozen=True)
class Coverage:
    case_id: str
    campaign_id: str
    scope_ids: tuple[str, ...]
    ad_id: str
    all_delivery_ids: tuple[str, ...]
    included_delivery_ids: tuple[str, ...]
    selected_report_ids: tuple[str, ...]
    excluded: tuple[ExcludedEvidence, ...]
    historical_spend_usd: Decimal
    included_spend_usd: Decimal
    measurement: tuple[object, ...] = ()
    compatibility_source: str | None = None


@dataclass(frozen=True)
class Metric:
    name: str
    formula: str
    unit: str
    state: MetricState
    coverage: Coverage
    value: Number | None
    ratio: Ratio | None = None
    reason: str | None = None


@dataclass(frozen=True)
class PoolingEvidence:
    case_id: str
    ad_id: str
    delivery_ids: tuple[str, ...]
    source_id: str
    disjoint: bool
    separate_markets: bool = False


@dataclass(frozen=True)
class CohortMetrics:
    metrics: Mapping[str, Metric]
    primary: Metric
    secondary: Metric
    financial: FinancialResolution


@dataclass(frozen=True)
class CaseMetrics:
    context: CaseContext
    historical_spend_usd: Decimal
    placements: Mapping[tuple[str, str], CohortMetrics]


@dataclass(frozen=True)
class MetricComparison:
    absolute_difference: Decimal
    relative_percent: Ratio | None
    percentage_points: Decimal | None
    source_id: str
    exact_difference: Ratio


def compare_metrics(
    baseline: Metric, treatment: Metric, *, comparable_exposure_ref: str,
) -> MetricComparison:
    if not comparable_exposure_ref or baseline.coverage.case_id != treatment.coverage.case_id:
        raise ValueError("Comparison requires source-backed exposure compatibility within a case")
    if (
        (baseline.name, baseline.unit, baseline.coverage.measurement)
        != (treatment.name, treatment.unit, treatment.coverage.measurement)
        or baseline.state is not MetricState.AVAILABLE
        or treatment.state is not MetricState.AVAILABLE
        or set(baseline.coverage.included_delivery_ids) & set(treatment.coverage.included_delivery_ids)
    ):
        raise ValueError("Comparison groups must contain compatible complete independent observations")
    if baseline.value is None or treatment.value is None:
        raise ValueError("Comparison requires two defined values")
    left = baseline.ratio.exact if baseline.ratio is not None else Fraction(baseline.value)
    right = treatment.ratio.exact if treatment.ratio is not None else Fraction(treatment.value)
    change = right - left
    relative = change * 100 / left if left > 0 else None
    difference = _decimal(change)
    return MetricComparison(
        difference, Ratio(relative.numerator, relative.denominator) if relative is not None else None,
        difference if baseline.unit == "percent" else None, comparable_exposure_ref,
        Ratio(change.numerator, change.denominator),
    )


def _spend(rows: Sequence[DeliverySnapshots]) -> Decimal:
    return sum_money(tuple(row.delivery.spend_usd for row in rows))


def _cover(
    context: CaseContext,
    rows: Sequence[DeliverySnapshots],
    included: Sequence[DeliverySnapshots],
    report_ids: Sequence[str] = (),
    excluded: Sequence[ExcludedEvidence] = (),
    measurement: tuple[object, ...] = (),
    proof: PoolingEvidence | None = None,
) -> Coverage:
    return Coverage(
        context.request.case_id, context.request.campaign_id,
        tuple(sorted({r.delivery.scope_id for r in rows})), rows[0].delivery.ad_id,
        tuple(r.delivery.delivery_id for r in rows), tuple(r.delivery.delivery_id for r in included),
        tuple(report_ids), tuple(excluded), _spend(rows), _spend(included), measurement,
        proof.source_id if proof is not None else None,
    )


def _measurement(row: DeliverySnapshots, secondary: bool, context: CaseContext) -> tuple:
    snapshot = row.secondary if secondary else row.outcome
    report = snapshot.metric_primitives
    if secondary:
        return (report.metric, report.window_days)
    return (report.event, context.requirements.qualifying_outcome, report.measurement_definition,
            snapshot.window_start, snapshot.window_end)


def _cohort_measurement(
    context: CaseContext,
    rows: Sequence[DeliverySnapshots],
    *,
    secondary: bool,
    pooling: PoolingEvidence | None,
    observed_only: bool,
    pool_reason: str | None,
) -> tuple[Coverage, MetricState, str | None]:
    observed = []
    excluded = []
    signatures = set()
    for row in rows:
        snapshot = row.secondary if secondary else row.outcome
        report = snapshot.metric_primitives
        if report is None:
            excluded.append(ExcludedEvidence(
                row.delivery.delivery_id,
                snapshot.availability.value if snapshot.availability is not None else snapshot.state.value,
                snapshot.selected.report_id if snapshot.selected is not None else None,
                snapshot.selected,
            ))
            continue
        if secondary:
            if report.metric != context.request.secondary_metric:
                raise ValueError("Secondary snapshot does not match the requested metric")
        elif report.event != context.request.success_event or report.stage != "outcome":
            raise ValueError("Outcome snapshot does not match the qualifying event and stage")
        if report.delivery_id != row.delivery.delivery_id or report.reported_on > context.request.as_of:
            raise ValueError("Snapshot is outside the case delivery or cutoff")
        observed.append(row)
        signatures.add(_measurement(row, secondary, context))

    if pool_reason or len(signatures) > 1:
        reason = pool_reason or "incompatible_measurement_definitions_or_windows"
        exclusions = [*excluded, *(ExcludedEvidence(
            row.delivery.delivery_id, reason,
            (row.secondary if secondary else row.outcome).selected.report_id,
            (row.secondary if secondary else row.outcome).selected,
        ) for row in observed)]
        return _cover(context, rows, (), excluded=exclusions, proof=pooling), MetricState.INCOMPATIBLE, reason

    state = MetricState.AVAILABLE
    reason = None
    if excluded:
        reasons = {entry.reason for entry in excluded}
        if observed_only and observed:
            state, reason = MetricState.PARTIAL, "observed_deliveries_only"
        else:
            state = (
                MetricState.PENDING if Availability.PENDING in reasons
                else MetricState.PROVISIONAL if reasons & {Availability.PROVISIONAL, Availability.PARTIAL_WINDOW}
                else MetricState.UNDEFINED if reasons == {Availability.UNUSABLE_DENOMINATOR}
                else MetricState.INCOMPATIBLE if "ambiguous" in reasons
                else MetricState.MISSING
            )
            reason = "incomplete_cohort"
            excluded.extend(ExcludedEvidence(
                row.delivery.delivery_id, "held_with_incomplete_cohort",
                (row.secondary if secondary else row.outcome).selected.report_id,
                (row.secondary if secondary else row.outcome).selected,
            ) for row in observed)
            observed = []
    reports = [(row.secondary if secondary else row.outcome).metric_primitives.report_id for row in observed]
    return (_cover(context, rows, observed, reports, excluded, next(iter(signatures), ()), pooling),
            state, reason)


def _metric(name, formula, unit, coverage, state, value=None, *, ratio=None, reason=None):
    if ratio is not None:
        value = ratio.value
    return Metric(name, formula, unit, state, coverage, value, ratio, reason)


def _ratio_metric(name, formula, unit, coverage, state, numerator, denominator, reason=None):
    ratio = divide(numerator, denominator)
    if ratio is None and state in (MetricState.AVAILABLE, MetricState.PARTIAL):
        state, reason = MetricState.UNDEFINED, "zero_denominator"
    return _metric(name, formula, unit, coverage, state, ratio=ratio, reason=reason)


def _pool_reason(
    evidence: SelectedCaseEvidence, rows: Sequence[DeliverySnapshots], pooling: PoolingEvidence | None,
) -> str | None:
    if len(rows) == 1:
        return None
    request = evidence.context.request
    first = rows[0].delivery
    ids = {row.delivery.delivery_id for row in rows}
    if (
        pooling is None or not pooling.disjoint or not pooling.source_id
        or pooling.case_id != request.case_id or pooling.ad_id != first.ad_id
        or len(pooling.delivery_ids) != len(ids) or set(pooling.delivery_ids) != ids
    ):
        return "unverified_disjoint_cohorts"
    scopes = {scope.scope_id: scope for scope in evidence.scopes}
    dimensions = set()
    for row in rows:
        scope = scopes[row.delivery.scope_id]
        dimensions.add((
            scope.audience, scope.platform, scope.channel, scope.device, scope.os,
            scope.language, scope.age_band,
            () if pooling.separate_markets else (scope.country, scope.region),
        ))
    return "incompatible_scope_dimensions" if len(dimensions) > 1 else None


def _owned_rows(evidence: SelectedCaseEvidence) -> dict[str, DeliverySnapshots]:
    if not isinstance(evidence, SelectedCaseEvidence):
        raise ValueError("Owned case evidence is required")
    request = evidence.context.request
    scopes = {scope.scope_id: scope for scope in evidence.scopes}
    ads = {ad.ad_id: ad for ad in evidence.ads}
    if len(scopes) != len(evidence.scopes) or len(ads) != len(evidence.ads):
        raise ValueError("Duplicate scope or advertisement identities")
    deliveries = {}
    seen_reports: set[tuple[str, str]] = set()
    for row in evidence.deliveries:
        d = row.delivery
        scope, ad = scopes.get(d.scope_id), ads.get(d.ad_id)
        if (
            d.delivery_id in deliveries or d.delivery_date > request.as_of
            or scope is None or scope.case_id != request.case_id
            or ad is None or ad.campaign_id != request.campaign_id or ad.ad_source != "campaign"
        ):
            raise ValueError("Duplicate or out-of-case delivery")
        for family, snapshot in (("outcome", row.outcome), ("secondary", row.secondary)):
            report = snapshot.selected
            if report is None:
                continue
            key = (family, report.report_id)
            if key in seen_reports or report.delivery_id != d.delivery_id or not (
                d.delivery_date <= report.reported_on <= request.as_of
            ):
                raise ValueError("Duplicate or out-of-case selected report")
            if isinstance(report, OutcomeCandidate):
                if family != "outcome" or report.event != request.success_event or report.stage != "outcome":
                    raise ValueError("Outcome snapshot does not match the qualifying event and stage")
            elif family != "secondary" or report.metric != request.secondary_metric:
                raise ValueError("Secondary snapshot does not match the requested metric")
            seen_reports.add(key)
        deliveries[d.delivery_id] = row
    return deliveries


def calculate_cohort(
    evidence: SelectedCaseEvidence,
    delivery_ids: Sequence[str],
    *,
    pooling: PoolingEvidence | None = None,
    observed_only: bool = False,
    financial_terms: Sequence[FinancialTerms] = (),
) -> CohortMetrics:
    """Calculate a single ad cohort from explicit, unique owned delivery keys."""
    owned = _owned_rows(evidence)
    if not delivery_ids or len(delivery_ids) != len(set(delivery_ids)) or set(delivery_ids) - owned.keys():
        raise ValueError("Expected unique owned delivery IDs")
    return _calculate(
        evidence, tuple(owned[key] for key in sorted(delivery_ids)), pooling, observed_only, financial_terms
    )


def calculate_case(
    evidence: SelectedCaseEvidence, *, financial_terms: Sequence[FinancialTerms] = (),
) -> CaseMetrics:
    """Calculate scoped ad metrics. Unverified multiple deliveries retain historical spend."""
    groups = defaultdict(list)
    rows = _owned_rows(evidence)
    for row in rows.values():
        groups[(row.delivery.scope_id, row.delivery.ad_id)].append(row)
    placements = {
        key: _calculate(
            evidence, tuple(sorted(group, key=lambda r: r.delivery.delivery_id)), None, False, financial_terms
        )
        for key, group in sorted(groups.items())
    }
    return CaseMetrics(evidence.context, _spend(tuple(rows.values())), MappingProxyType(placements))


def _calculate(
    evidence: SelectedCaseEvidence,
    rows: Sequence[DeliverySnapshots],
    pooling: PoolingEvidence | None,
    observed_only: bool,
    financial_terms: Sequence[FinancialTerms],
) -> CohortMetrics:
    if len({row.delivery.ad_id for row in rows}) != 1:
        raise ValueError("Pooling requires one advertisement")
    context = evidence.context
    request = context.request
    pool_reason = _pool_reason(evidence, rows, pooling)
    raw = _cover(context, rows, rows, proof=pooling)
    spend = raw.historical_spend_usd
    impressions = sum_counts(tuple(row.delivery.impressions for row in rows))
    clicks = sum_counts(tuple(row.delivery.clicks for row in rows))
    available = MetricState.AVAILABLE
    metrics = {
        "historical_spend": _metric("historical_spend", "delivery", "USD", raw, available, spend),
        "impressions": _metric("impressions", "delivery", "count", raw, available, impressions),
        "clicks": _metric("clicks", "delivery", "count", raw, available, clicks),
    }
    for name, formula, unit, n, d in (
        ("ctr", "F17", "percent", 100 * clicks, impressions),
        ("cpc", "delivery", "USD/click", spend, clicks),
        ("cpm", "delivery", "USD/1000 impressions", _decimal(Fraction(spend) * 1000, exact=True), impressions),
    ):
        metrics[name] = (
            _metric(name, formula, unit, raw, MetricState.INCOMPATIBLE, reason=pool_reason)
            if pool_reason else _ratio_metric(name, formula, unit, raw, available, n, d)
        )

    oc, os, oreason = _cohort_measurement(
        context, rows, secondary=False, pooling=pooling, observed_only=observed_only, pool_reason=pool_reason
    )
    outcome_ids = set(oc.included_delivery_ids)
    outcomes = sum_counts(tuple(row.outcome.metric_primitives.count for row in rows
                                if row.delivery.delivery_id in outcome_ids)) if outcome_ids else None
    metrics["max_confirmed_outcomes"] = _metric(
        "max_confirmed_outcomes", "F02", "count", oc, os, outcomes, reason=oreason
    )
    for name, formula, unit, n, d in (
        ("cost_per_outcome", "F04" if len(outcome_ids) > 1 else "F01", "USD/outcome",
         oc.included_spend_usd if outcomes is not None else None, outcomes),
        ("outcomes_per_dollar", "efficiency", "outcomes/USD", outcomes, oc.included_spend_usd),
        ("outcomes_per_100_dollars", "efficiency", "outcomes/100 USD",
         100 * outcomes if outcomes is not None else None, oc.included_spend_usd),
    ):
        metrics[name] = _ratio_metric(name, formula, unit, oc, os, n, d, oreason)

    sc, ss, sreason = _cohort_measurement(
        context, rows, secondary=True, pooling=pooling, observed_only=observed_only, pool_reason=pool_reason
    )
    secondary_ids = set(sc.included_delivery_ids)
    observed = [row.secondary.metric_primitives for row in rows if row.delivery.delivery_id in secondary_ids]
    numerator = sum_counts(tuple(report.numerator for report in observed)) if observed else None
    denominator = sum_counts(tuple(report.denominator for report in observed)) if observed else None
    metrics["secondary_numerator"] = _metric("secondary_numerator", "F03", "count", sc, ss, numerator, reason=sreason)
    metrics["secondary_denominator"] = _metric("secondary_denominator", "F03", "count", sc, ss, denominator, reason=sreason)
    secondary = _ratio_metric(
        request.secondary_metric, "F04" if len(observed) > 1 else "F03", "percent", sc, ss,
        100 * numerator if numerator is not None else None, denominator, sreason,
    )
    metrics["secondary_rate"] = secondary
    headroom = None
    if secondary.ratio is not None:
        scaled = Fraction(request.secondary_limit_pct) * denominator - 100 * numerator
        if request.secondary_operator is SecondaryOperator.AT_LEAST:
            scaled = -scaled
        headroom = Ratio(_decimal(scaled, exact=True), denominator)
    metrics["secondary_headroom"] = _metric(
        "secondary_headroom", "F03", "percentage points", sc, secondary.state,
        ratio=headroom, reason=secondary.reason,
    )

    financial = FinancialResolution(None, "not_applicable")
    if request.objective is Objective.NET_VALUE:
        financial = resolve_financial_terms(context, raw.ad_id, financial_terms)
        terms = financial.terms
        if terms is not None:
            for name, amount in (("outcome_value", terms.unit_value), ("incentive_cost", terms.incentive)):
                metrics[name] = _metric(
                    name, "F05", "USD/outcome", raw,
                    available if amount is not None else MetricState.MISSING, amount, reason=financial.reason,
                )
        result = contribution(outcomes, oc.included_spend_usd, terms) if (
            outcomes is not None and terms is not None and financial.reason == "resolved"
        ) else None
        state = MetricState.UNRESOLVED_FINANCIAL if outcomes is not None and result is None else os
        detail = financial.reason if state is MetricState.UNRESOLVED_FINANCIAL else oreason
        for name, formula, value in (
            ("gross_outcome_contribution", "F05", result.gross if result else None),
            ("net_value", "F05", result.net if result else None),
            ("one_reversal_delta", "F06", result.one_reversal_delta if result else None),
        ):
            metrics[name] = _metric(name, formula, "USD", oc, state, value, reason=detail)
        metrics["net_per_media_dollar"] = _ratio_metric(
            "net_per_media_dollar", "F06", "USD/USD", oc, state,
            result.net if result is not None else None, oc.included_spend_usd, detail,
        )
    return CohortMetrics(MappingProxyType(metrics), metrics[request.objective.value], secondary, financial)
