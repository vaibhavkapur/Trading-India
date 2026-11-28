"""European index option value and sensitivities, zero dividend yield, ACT/365F."""

from dataclasses import dataclass
from math import erfc, exp, log, pi, sqrt

from .contracts import Greeks


def cdf(value):
    return erfc(-value / sqrt(2)) / 2


@dataclass(frozen=True)
class Valuation:
    price_inr: float
    greeks: Greeks


def european(spot, strike, years, rate, volatility, right) -> Valuation:
    root_t = sqrt(years)
    vol_t = volatility * root_t
    d1 = (log(spot / strike) + (rate + volatility**2 / 2) * years) / vol_t
    d2 = d1 - vol_t
    density = exp(-0.5 * d1**2) / sqrt(2 * pi)
    discounted_strike = strike * exp(-rate * years)
    sign = 1 if right == "CE" else -1
    delta = sign * cdf(sign * d1)
    exercise = sign * cdf(sign * d2)
    price = spot * delta - discounted_strike * exercise
    theta = -spot * density * volatility / (2 * root_t) - rate * discounted_strike * exercise
    return Valuation(
        max(0.0, price),
        Greeks(
            delta_units=delta,
            gamma_units_per_inr=density / (spot * vol_t),
            vega_inr_per_vol_point=spot * density * root_t / 100,
            theta_inr_per_day=theta / 365,
            rho_inr_per_rate_point=discounted_strike * years * exercise / 100,
        ),
    )
