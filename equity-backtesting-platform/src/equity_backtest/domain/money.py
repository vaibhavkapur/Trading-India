"""Exact arithmetic for prices, cash and rates.

Prices, cash, charges and P&L are integers counted in units of 10^-4 INR (one hundredth
of a paisa), written ``*_e4`` in field names. Quantities are whole shares, so
``price * quantity`` is exact money. Rates are exact fractions. Every rounding states its
direction, and floats are refused at the boundary rather than rounded.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Union

from ..errors import invalid

PRICE_DECIMALS = 4
PRICE_SCALE = 10**PRICE_DECIMALS
PAISA_E4 = PRICE_SCALE // 100

Amount = Union[int, str, Decimal]

ROUNDING_MODES = ("half_up", "half_even", "ceil", "floor")


def _to_decimal(value: Amount, what: str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise invalid(
            f"{what} must be an integer, a decimal string or a Decimal, not {type(value).__name__}",
            value=repr(value),
        )
    if isinstance(value, Decimal):
        number = value
    else:
        try:
            number = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise invalid(f"{what} is not a number", value=repr(value)) from exc
    if not number.is_finite():
        raise invalid(f"{what} must be finite", value=repr(value))
    return number


def to_e4(value: Amount, what: str = "amount") -> int:
    """Convert an INR amount to integer units. More than four decimals is an error."""
    scaled = _to_decimal(value, what) * PRICE_SCALE
    if scaled != scaled.to_integral_value():
        raise invalid(f"{what} has more than {PRICE_DECIMALS} decimal places", value=str(value))
    return int(scaled)


def fmt_e4(units: int) -> str:
    """Render integer units as an exact decimal string with four places."""
    sign = "-" if units < 0 else ""
    whole, frac = divmod(abs(units), PRICE_SCALE)
    return f"{sign}{whole}.{frac:0{PRICE_DECIMALS}d}"


def fmt_inr(units: int) -> str:
    """Human-readable rupees with two places, rounded half-up. For display only."""
    paise = round_fraction(Fraction(abs(units), PAISA_E4), 1, "half_up")
    whole, frac = divmod(paise, 100)
    return f"{'-' if units < 0 else ''}{whole:,}.{frac:02d}"


def parse_fraction(value: Amount, what: str = "rate") -> Fraction:
    """An exact fraction from an integer or decimal string."""
    return Fraction(_to_decimal(value, what))


def bps(value: Amount, what: str = "rate") -> Fraction:
    """Basis points as an exact fraction of notional."""
    return parse_fraction(value, what) / 10_000


def round_fraction(value: Fraction, quantum: int, mode: str) -> int:
    """Round ``value`` to a multiple of ``quantum`` and return it as an integer."""
    if quantum <= 0:
        raise invalid("rounding quantum must be positive", quantum=quantum)
    scaled = value / quantum
    floor = scaled.numerator // scaled.denominator
    remainder = scaled - floor
    if remainder == 0 or mode == "floor":
        steps = floor
    elif mode == "ceil":
        steps = floor + 1
    elif mode == "half_up":
        # Ties move away from zero for the non-negative amounts this is used on.
        steps = floor + 1 if remainder >= Fraction(1, 2) else floor
    elif mode == "half_even":
        if remainder > Fraction(1, 2) or (remainder == Fraction(1, 2) and floor % 2 == 1):
            steps = floor + 1
        else:
            steps = floor
    else:
        raise invalid("unknown rounding mode", mode=mode, allowed=list(ROUNDING_MODES))
    return steps * quantum


def div_half_even(numerator: int, denominator: int) -> int:
    """Integer division rounded to nearest, ties to even."""
    return round_fraction(Fraction(numerator, denominator), 1, "half_even")


def round_to_tick(price_e4: int, tick_e4: int, *, up: bool) -> int:
    """Move a price onto the tick grid. Never returns less than one tick."""
    steps = Fraction(price_e4, tick_e4)
    whole = steps.numerator // steps.denominator
    if up and steps != whole:
        whole += 1
    return max(1, whole) * tick_e4
