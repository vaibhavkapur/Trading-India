"""M4: optional historical risk metrics with minimum data requirements.

Method: one-day historical simulation on a delta-linear book. For each past
day ``t`` the hypothetical P&L is ``sum_u(net_delta_exposure_u * return_u,t)``
using simple daily returns. Options enter through their delta only, so
gamma and vega are not captured; the stress scenarios cover non-linearity.

The metric is refused, with a reason, unless all of these hold:

* every underlying with non-zero exposure has price history,
* at least ``lookback_observations`` aligned daily returns exist,
* the latest return is no older than ``max_history_age_days``.

Tail convention for ``n`` observations at confidence ``c``: with
``k = ceil(n * (1 - c))`` (exact rational arithmetic), VaR is the k-th worst
P&L and expected shortfall is the mean of the k worst, both reported as
positive losses. These are estimates and are computed in floating point.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Optional, Protocol

import numpy as np
import numpy.typing as npt

from cross_broker_risk.domain.models import HistoricalRisk, HistoricalStatus, TailMetric
from cross_broker_risk.domain.money import money_from_float
from cross_broker_risk.errors import ErrorCode

METHOD = (
    "historical simulation; 1-day horizon; delta-linear "
    "(pnl_t = sum over underlyings of net delta exposure x simple daily return); "
    "VaR = k-th worst pnl and ES = mean of k worst, k = ceil(n x (1 - confidence))"
)


@dataclass(frozen=True)
class ReturnsTable:
    """Aligned simple daily returns: one row per date, one column per key."""

    keys: tuple[str, ...]
    dates: tuple[date, ...]
    matrix: npt.NDArray[np.float64]
    missing_keys: tuple[str, ...]
    dates_dropped: int


class HistorySource(Protocol):
    def aligned_returns(self, keys: Sequence[str], until: date) -> ReturnsTable: ...


@dataclass(frozen=True)
class HistoricalRules:
    lookback_observations: int
    confidence_levels: tuple[Decimal, ...]
    max_history_age_days: int
    trading_days_per_year: int


def tail_count(observations: int, confidence: Decimal) -> int:
    return max(1, math.ceil(Fraction(observations) * (1 - Fraction(confidence))))


def _unavailable(code: ErrorCode, detail: str, partial: bool) -> HistoricalRisk:
    return HistoricalRisk(
        status=HistoricalStatus.UNAVAILABLE,
        reason=code,
        detail=detail,
        method=METHOD,
        based_on_partial_data=partial,
    )


def historical_risk(
    net_delta_by_underlying: Mapping[str, Decimal],
    table: Optional[ReturnsTable],
    valuation_date: date,
    rules: HistoricalRules,
    based_on_partial_data: bool,
) -> HistoricalRisk:
    exposed = {k: v for k, v in net_delta_by_underlying.items() if v != 0}
    if not exposed:
        return _unavailable(
            ErrorCode.INVALID_INPUT, "no valued delta exposure to analyse", based_on_partial_data
        )
    if table is None:
        return _unavailable(
            ErrorCode.SOURCE_UNAVAILABLE,
            "no price history source configured",
            based_on_partial_data,
        )

    missing = sorted(set(table.missing_keys) | (set(exposed) - set(table.keys)))
    if missing:
        return _unavailable(
            ErrorCode.INSUFFICIENT_HISTORY,
            "no price history for: " + ", ".join(missing),
            based_on_partial_data,
        )

    observations = len(table.dates)
    if observations < rules.lookback_observations:
        return _unavailable(
            ErrorCode.INSUFFICIENT_HISTORY,
            f"{observations} aligned daily returns available, "
            f"{rules.lookback_observations} required",
            based_on_partial_data,
        )

    age_days = (valuation_date - table.dates[-1]).days
    if age_days > rules.max_history_age_days:
        return _unavailable(
            ErrorCode.STALE_INPUT,
            f"latest return is {age_days} days before the valuation date "
            f"(limit {rules.max_history_age_days})",
            based_on_partial_data,
        )

    window = rules.lookback_observations
    returns = table.matrix[-window:, :]
    exposure_vector = np.array(
        [float(exposed.get(key, Decimal(0))) for key in table.keys], dtype=np.float64
    )
    # Elementwise product and row sum instead of `returns @ exposure_vector`:
    # the matrix product goes through the platform BLAS, and Apple's
    # Accelerate raises spurious floating-point warnings there (results were
    # verified equal to a math.fsum reference). This form has no BLAS
    # dependency, so it behaves the same on every platform.
    pnl = (returns * exposure_vector).sum(axis=1)
    ordered = np.sort(pnl)

    daily_vol = float(np.std(pnl, ddof=1))
    tail_metrics = []
    for confidence in rules.confidence_levels:
        k = tail_count(window, confidence)
        tail_metrics.append(
            TailMetric(
                confidence=confidence,
                tail_observations=k,
                var=money_from_float(-float(ordered[k - 1])),
                expected_shortfall=money_from_float(-float(np.mean(ordered[:k]))),
            )
        )

    return HistoricalRisk(
        status=HistoricalStatus.COMPUTED,
        method=METHOD,
        observations=window,
        window_start=table.dates[-window],
        window_end=table.dates[-1],
        dates_dropped_in_alignment=table.dates_dropped,
        daily_volatility=money_from_float(daily_vol),
        annualised_volatility=money_from_float(daily_vol * math.sqrt(rules.trading_days_per_year)),
        tail_metrics=tuple(tail_metrics),
        underlyings=tuple(sorted(exposed)),
        based_on_partial_data=based_on_partial_data,
    )
