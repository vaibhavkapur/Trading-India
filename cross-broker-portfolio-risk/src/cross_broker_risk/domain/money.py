"""Exact-decimal helpers. Money is INR, quantised to paise."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

ZERO = Decimal("0")
ONE = Decimal("1")
_PAISE = Decimal("0.01")
_RATIO = Decimal("0.000001")


def _quantise(value: Decimal, quantum: Decimal) -> Decimal:
    quantised = value.quantize(quantum, rounding=ROUND_HALF_EVEN)
    return abs(quantised) if quantised == 0 else quantised  # never emit "-0.00"


def money(value: Decimal) -> Decimal:
    """Quantise an INR amount to paise (banker's rounding)."""
    return _quantise(value, _PAISE)


def ratio(value: Decimal) -> Decimal:
    """Quantise a dimensionless ratio (share, delta, volatility) to 6 dp."""
    return _quantise(value, _RATIO)


def money_from_float(value: float) -> Decimal:
    """Convert a statistical estimate to paise.

    Only for values that are estimates by nature (model prices, VaR). Exact
    quantities such as notionals never pass through floats.
    """
    return money(Decimal(repr(value)))
