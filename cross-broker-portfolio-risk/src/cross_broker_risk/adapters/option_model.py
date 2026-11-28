"""Binds the ``OptionModel`` port to the shared pricing implementation.

Pricing is reused from the existing Trading-Risk ``stress-testing-platform``
(``pricing.value_european_option``, Black-Scholes-Merton) instead of being
re-implemented here. The dependency is pinned to an inspected commit in
``pyproject.toml``; ``tests/contract/test_option_model_contract.py`` checks
the behaviour this engine relies on, so an upstream change that alters it is
caught before it reaches a report.

Assumptions fixed by this binding: European exercise and zero dividend
yield. Both are recorded in ``docs/assumptions.md``.
"""

from __future__ import annotations

from stress_testing_platform.pricing import value_european_option

from cross_broker_risk.domain.models import OptionRight

_UPSTREAM_TYPE = {OptionRight.CALL: "call", OptionRight.PUT: "put"}
_DIVIDEND_YIELD = 0.0

MODEL_ID = "black-scholes-merton (Trading-Risk/stress-testing-platform, European, q=0)"


class SharedBsmOptionModel:
    """``OptionModel`` backed by the shared Black-Scholes-Merton pricer."""

    model_id = MODEL_ID

    def value(
        self,
        right: OptionRight,
        spot: float,
        strike: float,
        t_years: float,
        rate: float,
        sigma: float,
    ) -> tuple[float, float]:
        if spot <= 0 or strike <= 0 or t_years <= 0 or sigma <= 0:
            raise ValueError("spot, strike, time to expiry and volatility must be positive")
        valuation = value_european_option(
            _UPSTREAM_TYPE[right], spot, strike, t_years, rate, _DIVIDEND_YIELD, sigma
        )
        return float(valuation.price), float(valuation.delta)
