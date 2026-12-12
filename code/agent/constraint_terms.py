"""Parse the explicitly structured booking and testing language in the release."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re


@dataclass(frozen=True)
class TermSource:
    source_id: str
    text: str
    reported_on: date | None = None
    effective_on: date | None = None


@dataclass(frozen=True)
class QuoteIngredients:
    name: str
    source: TermSource
    media_per_arm_usd: Decimal | None = None
    fee_usd: Decimal | None = None
    total_usd: Decimal | None = None
    required_per_arm: int | None = None
    available_per_arm: int | None = None
    throughput_per_arm_per_day: int | None = None
    start_text: str | None = None
    review_days: int | None = None
    day_zero: bool = False
    exclusive_group: str | None = None
    clearance_not_before: date | None = None


@dataclass(frozen=True)
class BookingLeg:
    scope_id: str
    ad_id: str
    spend_usd: Decimal
    qualifying_outcomes: int
    secondary_numerator: int
    secondary_denominator: int


@dataclass(frozen=True)
class FixedOption:
    name: str
    legs: tuple[BookingLeg, ...]
    source: TermSource
    overlaps: tuple[str, ...] = ()
    maximum_purchases: int = 1
    proratable: bool = False


@dataclass(frozen=True)
class PortfolioRule:
    source: TermSource
    portfolio_limit_pct: Decimal
    local_market_limit_pct: Decimal | None


_REQUEST_QUOTE = re.compile(
    r"at least \$([\d.]+) of media per arm(?: plus a one-time \$([\d.]+) setup fee)?"
    r"|\$([\d.]+) per arm with no setup (?:charge|fee)",
    re.IGNORECASE,
)
_MEDIA_FLOOR = re.compile(r"\$(\d+(?:\.\d+)?)(?: of media for each arm|-per-arm minimum)", re.I)
_IKEA_QUOTE = re.compile(
    r"test slot is ([A-Z][a-z]+ \d+)\. The agreed media floor is \$([\d.]+) for each arm "
    r"and the experiment readout setup is \$([\d.]+) once\. Each arm must book (\d+) distinct "
    r"eligible recipients, with (\d+) available per arm in total and (\d+) assigned per arm per day\.",
    re.IGNORECASE,
)
_LONDON_QUOTE = re.compile(
    r"Media is \$([\d.]+) per arm with no setup charge\. The slot takes (\d+) unique eligible "
    r"people per arm, with (\d+) available per arm and room to assign (\d+) per arm each day\.",
    re.IGNORECASE,
)
_STANDARD = re.compile(
    r"Standard costs \$([\d.]+) total, needs (\d+) assigned users per arm, "
    r"has (\d+) available per arm in total, and delivers (\d+) per arm per day\."
)
_ACCELERATED = re.compile(
    r"Accelerated costs \$([\d.]+) total, needs (\d+) per arm, can deliver (\d+) per arm per day, "
    r"and has (\d+) approved unique users per arm in total"
)
_START = re.compile(r"Start ([A-Z][a-z]+ \d+)", re.IGNORECASE)
_REVIEW = re.compile(r"(?:allow|and allow) (two|\d+)(?: more)? days after delivery", re.IGNORECASE)
_CLEARANCE = re.compile(r"talent clearance for the new overlay begins (\d{4}-\d{2}-\d{2})\.", re.I)
_STANDALONE = re.compile(
    r"([A-Za-z]+) (?:video|text): spend \$([\d.]+) on (ad_\d+) in \1 for (\d+) qualifying orders "
    r"from (\d+) installs with (\d+) expected uninstalls?\."
)
_BUNDLE = re.compile(
    r"Two-market bundle: spend \$([\d.]+) on ([A-Za-z]+) (ad_\d+) for (\d+) qualifying orders "
    r"and \$([\d.]+) on ([A-Za-z]+) (ad_\d+) for (\d+)\. The bundle projects "
    r"(\d+) uninstall[s]? from (\d+) \2 installs and (\d+) from (\d+) \6 installs\."
)
_PORTFOLIO = re.compile(r"Apply the ([\d.]+)% secondary limit to the rollout using its combined")
_LOCAL = re.compile(r"There is also a ([\d.]+)% uninstall cap in every funded market")


def quotes(source: TermSource) -> tuple[QuoteIngredients, ...]:
    text = source.text
    day_zero = "The start date is day zero." in text
    review = _REVIEW.search(text)
    days = (2 if review[1].casefold() == "two" else int(review[1])) if review else None
    ikea = _IKEA_QUOTE.search(text)
    if ikea:
        start, media, fee, needed, inventory, daily = ikea.groups()
        return (QuoteIngredients(
            "signed test slot", source, Decimal(media), Decimal(fee),
            required_per_arm=int(needed), available_per_arm=int(inventory),
            throughput_per_arm_per_day=int(daily), start_text=start, review_days=days, day_zero=day_zero,
        ),)
    london = _LONDON_QUOTE.search(text)
    if london:
        media, needed, inventory, daily = london.groups()
        clearance = _CLEARANCE.search(text)
        return (QuoteIngredients(
            "signed test slot", source, Decimal(media), Decimal(0),
            required_per_arm=int(needed), available_per_arm=int(inventory),
            throughput_per_arm_per_day=int(daily), review_days=days, day_zero=day_zero,
            clearance_not_before=date.fromisoformat(clearance[1]) if clearance else None,
        ),)
    standard, accelerated = _STANDARD.search(text), _ACCELERATED.search(text)
    if standard and accelerated:
        start = _START.search(text)
        return tuple(QuoteIngredients(
            name, source, total_usd=Decimal(cost), required_per_arm=int(needed),
            available_per_arm=int(inventory), throughput_per_arm_per_day=int(daily),
            start_text=start[1] if start else None, review_days=days, day_zero=day_zero,
            exclusive_group=source.source_id if "mutually exclusive" in text else None,
        ) for name, (cost, needed, inventory, daily) in (
            ("standard", standard.groups()), ("accelerated", (*accelerated.groups()[:2], accelerated[4], accelerated[3])),
        ))
    simple = _REQUEST_QUOTE.search(text)
    if simple:
        media, fee, no_setup = simple.groups()
        return (QuoteIngredients(
            "request test quote", source, Decimal(media or no_setup),
            Decimal(fee) if fee is not None else Decimal(0) if no_setup else None,
        ),)
    floor = _MEDIA_FLOOR.search(text)
    if floor:
        return (QuoteIngredients("request test quote", source, media_per_arm_usd=Decimal(floor[1])),)
    return ()


def portfolio_rule(source: TermSource) -> PortfolioRule | None:
    combined = _PORTFOLIO.search(source.text)
    if combined is None:
        return None
    local = _LOCAL.search(source.text)
    return PortfolioRule(source, Decimal(combined[1]), Decimal(local[1]) if local else None)


def fixed_options(source: TermSource, market_ads: dict[tuple[str, str], str]) -> tuple[FixedOption, ...]:
    """Extract the released signed standalone/bundle grammar with exact placement binding."""
    solo = _STANDALONE.findall(source.text)
    bundle = _BUNDLE.search(source.text)
    if not (
        len(solo) == 2 and bundle and "Buy each option at most once." in source.text
        and "The bundle overlaps both standalone buys." in source.text
        and "fixed and cannot be prorated" in source.text
    ):
        return ()

    def leg(market: str, price: str, ad: str, outcomes: str, exposures: str, events: str) -> BookingLeg:
        return BookingLeg(market_ads[market.casefold(), ad], ad, Decimal(price),
                          int(outcomes), int(events), int(exposures))

    price_a, market_a, ad_a, q_a, price_b, market_b, ad_b, q_b, n_a, d_a, n_b, d_b = bundle.groups()
    try:
        a = leg(market_a, price_a, ad_a, q_a, d_a, n_a)
        b = leg(market_b, price_b, ad_b, q_b, d_b, n_b)
        names = tuple(market for market, *_ in solo)
        if {(market_a, ad_a), (market_b, ad_b)} != {(r[0], r[2]) for r in solo}:
            return ()
        return (
            *(FixedOption(record[0], (leg(*record),), source, ("bundle",)) for record in solo),
            FixedOption("bundle", (a, b), source, names),
        )
    except KeyError:
        return ()
