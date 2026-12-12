"""Source-bound unit economics for historical contribution calculations."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
import re

from .requests import CaseContext


class FinancialBasis(StrEnum):
    STRUCTURED = "structured_unit_contribution"
    NET_OF_OFFER_CREDITS = "includes_offer_credits"
    BEFORE_INCENTIVE = "before_separate_incentive"
    RESERVATION_ONLY = "reservation_only"


@dataclass(frozen=True)
class FinancialTerms:
    case_id: str
    ad_id: str
    unit_value: Decimal
    incentive: Decimal | None
    basis: FinancialBasis
    source_id: str
    source_text: str
    reported_on: date | None = None
    effective_on: date | None = None
    reservation_price: Decimal | None = None

    def __post_init__(self) -> None:
        for amount in (self.unit_value, self.incentive, self.reservation_price):
            if amount is not None and (
                not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0
            ):
                raise ValueError("Financial terms require finite nonnegative Decimal amounts")
        if not isinstance(self.unit_value, Decimal):
            raise ValueError("Financial terms require a unit value")
        if not (self.case_id and self.ad_id and self.source_id and self.source_text):
            raise ValueError("Financial terms require scope and source provenance")
        if not isinstance(self.basis, FinancialBasis):
            raise ValueError("Financial terms require an explicit economic basis")
        if (self.reported_on is None) != (self.effective_on is None):
            raise ValueError("Dated financial terms require both publication and effectivity")
        if self.reservation_price is not None and self.basis is not FinancialBasis.RESERVATION_ONLY:
            raise ValueError("A reservation price requires a reservation-only basis")


@dataclass(frozen=True)
class FinancialResolution:
    terms: FinancialTerms | None
    reason: str


_DATED_REQUEST = re.compile(
    r"The signed contribution terms published and effective on (\d{4}-\d{2}-\d{2}) "
    r"are \$([0-9]+(?:\.[0-9]+)?) per qualifying unit for (ad_\d+) and "
    r"\$([0-9]+(?:\.[0-9]+)?) for (ad_\d+)\. These amounts already reflect returns and offer credits\.",
    re.IGNORECASE,
)
_RESERVATION = re.compile(
    r"Signed account finance terms for this full \$([0-9]+(?:\.[0-9]+)?) booking\. "
    r"Contribution is \$([0-9]+(?:\.[0-9]+)?) ",
    re.IGNORECASE,
)
_REQUESTS_SEPARATE_CHARGE = re.compile(
    r"subtract the per-order incentive|before (?:the per-order )?incentive|deduct the .* incentive",
    re.IGNORECASE,
)


def reservation_terms(
    *, case_id: str, ad_id: str, source_id: str, source_text: str,
    reported_on: date, effective_on: date, incentive: Decimal | None,
) -> FinancialTerms | None:
    """Parse a verified reservation quote for later booking calculations."""
    match = _RESERVATION.search(source_text)
    if match is None:
        return None
    return FinancialTerms(
        case_id, ad_id, Decimal(match[2]), incentive, FinancialBasis.RESERVATION_ONLY,
        source_id, source_text, reported_on, effective_on, Decimal(match[1]),
    )


def _request_source(context: CaseContext, field: str) -> str:
    origin = context.request.origin
    return f"{origin.source.relative_path}:{origin.first_line}:{field}"


def resolve_financial_terms(
    context: CaseContext, ad_id: str, supplied: Sequence[FinancialTerms] = (),
) -> FinancialResolution:
    """Resolve historical terms without using booking prices or future terms."""
    request = context.request
    eligible = []
    booking = "reservations are full-budget alternatives" in request.question.casefold()
    for terms in supplied:
        if terms.case_id != request.case_id or terms.ad_id != ad_id:
            continue
        if terms.reported_on is not None and terms.reported_on > request.as_of:
            continue
        if terms.effective_on is not None and terms.effective_on > request.as_of:
            continue
        if terms.basis is FinancialBasis.RESERVATION_ONLY:
            booking = True
            continue
        eligible.append(terms)

    for match in _DATED_REQUEST.finditer(request.question):
        try:
            signed_day = date.fromisoformat(match[1])
        except ValueError:
            return FinancialResolution(None, "invalid_request_economics_date")
        if signed_day <= request.as_of:
            for amount, variant in ((match[2], match[3]), (match[4], match[5])):
                if variant == ad_id:
                    eligible.append(FinancialTerms(
                        request.case_id, ad_id, Decimal(amount), request.incentive_cost_usd,
                        FinancialBasis.NET_OF_OFFER_CREDITS, _request_source(context, "question"),
                        match[0], signed_day, signed_day,
                    ))

    if request.outcome_value_usd is not None:
        eligible.append(FinancialTerms(
            request.case_id, ad_id, request.outcome_value_usd, request.incentive_cost_usd,
            FinancialBasis.BEFORE_INCENTIVE if _REQUESTS_SEPARATE_CHARGE.search(request.question)
            else FinancialBasis.STRUCTURED,
            _request_source(context, "outcome_value_usd"),
            f"outcome_value_usd={request.outcome_value_usd}; incentive_cost_usd="
            f"{request.incentive_cost_usd if request.incentive_cost_usd is not None else ''}",
        ))
    if not eligible:
        return FinancialResolution(None, "reservation_only" if booking else "missing_unit_value")
    if len({(t.unit_value, t.incentive, t.basis) for t in eligible}) > 1:
        return FinancialResolution(None, "conflicting_unit_economics")
    chosen = min(eligible, key=lambda t: (t.reported_on is None, t.source_id, t.source_text))
    if chosen.basis is FinancialBasis.BEFORE_INCENTIVE and chosen.incentive is None:
        return FinancialResolution(chosen, "missing_separate_incentive")
    if chosen.basis is FinancialBasis.NET_OF_OFFER_CREDITS and chosen.incentive not in (None, Decimal(0)):
        return FinancialResolution(chosen, "conflicting_incentive_basis")
    return FinancialResolution(chosen, "resolved")
