"""Independent reference calculations, used only by tests.

This module deliberately shares no code with the engine or with the upstream
pricer it reuses: the normal CDF comes from ``statistics.NormalDist`` rather
than ``math.erf``, and the implied-volatility solver is written separately.
It is the source of the option-dependent numbers in
``fixtures/expected/baseline.json``, so those expected values are derived
independently instead of being copied from the engine's own output.

Quantisation follows the documented rules (assumption A9): implied
volatility and delta to 6 dp, unit option price to 4 dp, money to paise,
all with banker's rounding.
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_EVEN, Decimal
from statistics import NormalDist

_N = NormalDist()


def _q(value: float, places: str) -> Decimal:
    return Decimal(repr(value)).quantize(Decimal(places), rounding=ROUND_HALF_EVEN)


def paise(value: Decimal) -> Decimal:
    quantised = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return abs(quantised) if quantised == 0 else quantised


def bs_price_delta(
    right: str, spot: float, strike: float, t: float, rate: float, sigma: float
) -> tuple[float, float]:
    """Black-Scholes price and delta for a European option, no dividends."""
    root_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * t) / (sigma * root_t)
    d2 = d1 - sigma * root_t
    discount = math.exp(-rate * t)
    if right == "CE":
        return spot * _N.cdf(d1) - strike * discount * _N.cdf(d2), _N.cdf(d1)
    return strike * discount * _N.cdf(-d2) - spot * _N.cdf(-d1), _N.cdf(d1) - 1.0


def implied_vol(
    right: str, price: float, spot: float, strike: float, t: float, rate: float
) -> float:
    low, high = 1e-4, 5.0
    for _ in range(200):
        mid = 0.5 * (low + high)
        if bs_price_delta(right, spot, strike, t, rate, mid)[0] < price:
            low = mid
        else:
            high = mid
    return 0.5 * (low + high)


def option_reference(
    right: str,
    premium: Decimal,
    spot: Decimal,
    strike: Decimal,
    t: Decimal,
    rate: Decimal,
    units: Decimal,
) -> dict[str, Decimal]:
    """Implied vol, delta and delta exposure for one option position."""
    iv = _q(
        implied_vol(right, float(premium), float(spot), float(strike), float(t), float(rate)),
        "0.000001",
    )
    _, delta = bs_price_delta(right, float(spot), float(strike), float(t), float(rate), float(iv))
    delta_q = _q(delta, "0.000001")
    return {
        "implied_vol": iv,
        "delta": delta_q,
        "delta_exposure": paise(units * delta_q * spot),
    }


def option_stress_pnl(
    right: str,
    iv: Decimal,
    spot: Decimal,
    strike: Decimal,
    t: Decimal,
    rate: Decimal,
    units: Decimal,
    spot_shock: Decimal,
    iv_shift: Decimal,
) -> Decimal:
    """Full-revaluation P&L: model value after the shock minus model value before."""
    base, _ = bs_price_delta(right, float(spot), float(strike), float(t), float(rate), float(iv))
    shocked_vol = max(iv + iv_shift, Decimal("0.0001"))
    shocked, _ = bs_price_delta(
        right,
        float(spot * (1 + spot_shock)),
        float(strike),
        float(t),
        float(rate),
        float(shocked_vol),
    )
    return paise(units * (_q(shocked, "0.0001") - _q(base, "0.0001")))
