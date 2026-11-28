"""Option model port and implied-volatility solver.

The engine does not own a pricing formula. It depends on an ``OptionModel``
port; the adapter in ``adapters/option_model.py`` binds it to the shared
Black-Scholes-Merton implementation from the Trading-Risk stress platform.

Model inputs and outputs are floats because they are estimates. Callers
quantise them to decimals before they touch money.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Optional, Protocol

from cross_broker_risk.domain.models import OptionRight

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving
_SECONDS_PER_YEAR = Decimal(365 * 24 * 60 * 60)  # ACT/365
_TTE_QUANTUM = Decimal("0.00000001")

IV_MIN = 1e-4
IV_MAX = 5.0
_BISECTION_STEPS = 100


class OptionModel(Protocol):
    def value(
        self,
        right: OptionRight,
        spot: float,
        strike: float,
        t_years: float,
        rate: float,
        sigma: float,
    ) -> tuple[float, float]:
        """Return ``(price, delta)`` per unit of underlying."""
        ...


def expiry_datetime_utc(expiry: date, expiry_time_ist: time) -> datetime:
    return datetime.combine(expiry, expiry_time_ist, tzinfo=IST).astimezone(timezone.utc)


def time_to_expiry_years(
    expiry: date, expiry_time_ist: time, valuation_time: datetime
) -> Optional[Decimal]:
    """ACT/365 year fraction to expiry, or ``None`` if already expired."""
    remaining = expiry_datetime_utc(expiry, expiry_time_ist) - valuation_time
    seconds = Decimal(int(remaining.total_seconds()))
    years = (seconds / _SECONDS_PER_YEAR).quantize(_TTE_QUANTUM, rounding=ROUND_HALF_EVEN)
    return years if years > 0 else None


def implied_volatility(
    model: OptionModel,
    right: OptionRight,
    price: float,
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
) -> Optional[float]:
    """Solve for the volatility that reproduces ``price`` by bisection.

    Returns ``None`` when the price lies outside what the model can produce
    between ``IV_MIN`` and ``IV_MAX`` (for example a premium at or below
    intrinsic value). The caller must then treat the Greeks as unknown.
    """
    try:
        low_price = model.value(right, spot, strike, t_years, rate, IV_MIN)[0]
        high_price = model.value(right, spot, strike, t_years, rate, IV_MAX)[0]
        if not (low_price < price < high_price):
            return None
        low, high = IV_MIN, IV_MAX
        for _ in range(_BISECTION_STEPS):
            mid = (low + high) / 2.0
            if model.value(right, spot, strike, t_years, rate, mid)[0] < price:
                low = mid
            else:
                high = mid
        return (low + high) / 2.0
    except (ArithmeticError, ValueError):
        return None
