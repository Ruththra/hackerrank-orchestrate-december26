"""Exact reviewed-cohort and unit-economics sensitivity calculations."""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from .decision import event_bound
from .requests import SecondaryOperator


@dataclass(frozen=True)
class GuardrailSensitivity:
    rate_pct: Fraction
    headroom_points: Fraction
    event_boundary: int
    event_headroom: int
    changed_rate_pct: Fraction
    changed_passes: bool


def fixed_denominator_sensitivity(numerator: int, denominator: int, limit_pct: Decimal,
                                  operator: SecondaryOperator, *, event_delta: int = 0) -> GuardrailSensitivity:
    if (type(numerator) is not int or type(denominator) is not int or type(event_delta) is not int
            or not 0 <= numerator <= denominator or denominator <= 0
            or not 0 <= numerator + event_delta <= denominator):
        raise ValueError("Expected a positive fixed cohort and feasible observed and changed counts")
    threshold = Fraction(limit_pct)
    boundary = event_bound(limit_pct, denominator, operator)
    rate = Fraction(100 * numerator, denominator)
    changed = Fraction(100 * (numerator + event_delta), denominator)
    direction = 1 if operator is SecondaryOperator.AT_MOST else -1
    return GuardrailSensitivity(rate, direction * (threshold - rate), boundary,
                                direction * (boundary - numerator), changed,
                                direction * (threshold - changed) >= 0)


@dataclass(frozen=True)
class NetSensitivity:
    net_usd: Fraction
    changed_net_usd: Fraction
    break_even_unit_value_usd: Fraction | None
    tie_unit_value_usd: Fraction | None


def net_sensitivity(outcomes: Fraction, spend_usd: Decimal, unit_value_usd: Decimal,
                    incentive_usd: Decimal, *, reversed_outcomes: int = 0,
                    alternative_net_usd: Fraction | None = None) -> NetSensitivity:
    if (type(reversed_outcomes) is not int or not 0 <= reversed_outcomes <= outcomes
            or min(spend_usd, unit_value_usd, incentive_usd) < 0):
        raise ValueError("Invalid spend, outcome or incentive basis")
    spend, unit, incentive = map(Fraction, (spend_usd, unit_value_usd, incentive_usd))
    net = outcomes * (unit - incentive) - spend
    changed = (outcomes - reversed_outcomes) * (unit - incentive) - spend
    return NetSensitivity(net, changed, incentive + spend / outcomes if outcomes else None,
                          incentive + (spend + alternative_net_usd) / outcomes
                          if outcomes and alternative_net_usd is not None else None)
