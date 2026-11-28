"""European Black-Scholes-Merton model. Model arithmetic is per underlying unit."""

from dataclasses import asdict, dataclass
from math import erfc, exp, log, pi, sqrt
from typing import Optional


@dataclass(frozen=True)
class GreekEstimate:
    status: str
    iv: Optional[float] = None
    delta: Optional[float] = None
    gamma: Optional[float] = None
    vega: Optional[float] = None
    theta: Optional[float] = None
    rho: Optional[float] = None

    def fields(self):
        return asdict(self)


def cdf(x):
    return erfc(-x / sqrt(2)) / 2


def terms(s, k, t, r, q, vol):
    v = vol * sqrt(t)
    d1 = (log(s / k) + (r - q) * t) / v + v / 2
    return d1, d1 - v


def price(s, k, t, r, q, vol, right):
    d1, d2 = terms(s, k, t, r, q, vol)
    side = 1 if right == "C" else -1
    return side * (s * exp(-q * t) * cdf(side * d1) - k * exp(-r * t) * cdf(side * d2))


def estimate(s, k, t, r, q, premium, right):
    if t <= 0:
        return GreekEstimate("expired")
    side = 1 if right == "C" else -1
    ds, dk = exp(-q * t), exp(-r * t)
    lower = max(0, side * (s * ds - k * dk))
    upper = s * ds if right == "C" else k * dk
    if not lower < premium < upper:
        return GreekEstimate("outside_price_bounds")
    lo, hi = 0.0, 5.0
    if price(s, k, t, r, q, hi, right) < premium:
        return GreekEstimate("iv_unbracketed")
    for _ in range(72):
        vol = (lo + hi) / 2
        fitted = price(s, k, t, r, q, vol, right)
        if abs(fitted - premium) <= 1e-10:
            break
        if fitted < premium:
            lo = vol
        else:
            hi = vol
    if abs(fitted - premium) > 1e-7:
        return GreekEstimate("iv_not_converged")
    d1, d2 = terms(s, k, t, r, q, vol)
    density = exp(-d1 * d1 / 2) / sqrt(2 * pi)
    n1, n2 = cdf(side * d1), cdf(side * d2)
    theta = -s * ds * density * vol / (2 * sqrt(t)) + side * (q * s * ds * n1 - r * k * dk * n2)
    return GreekEstimate(
        "ok",
        vol,
        side * ds * n1,
        ds * density / (s * vol * sqrt(t)),
        s * ds * density * sqrt(t) / 100,
        theta / 365,
        side * k * dk * t * n2 / 100,
    )
