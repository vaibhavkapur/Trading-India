"""Point-in-time factor observations (milestone M1).

Given fundamentals that were public at the decision time and prices up to the as-of session,
compute every descriptor in ``domain.factor_definitions`` for every instrument. A descriptor
that cannot be computed is emitted as MISSING with a reason code; it is never set to zero.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import numpy as np
import polars as pl

from factor_engine.config import FactorConfig, LagConfig
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import (
    OBSERVATION_FRAME_SCHEMA,
    STATUS_MISSING,
    STATUS_OK,
    FactorObservationSet,
)
from factor_engine.domain.money import stable_id
from factor_engine.domain.timeutil import iso_utc, to_aware_utc, to_naive_utc
from factor_engine.services.market_data import PriceMatrix

ANNUALISATION_SESSIONS = 252


@dataclass(frozen=True)
class FactorComputation:
    observations: FactorObservationSet
    market_cap_paise: Dict[str, int]


def summarise_fundamentals(pit: pl.DataFrame) -> Dict[str, Dict[str, Any]]:
    """Per instrument: the four most recent known quarters, summed and checked for gaps."""
    if pit.height == 0:
        return {}
    period = pl.col("fiscal_period_end")
    latest_four = (
        pit.with_columns(
            (period.dt.year() * 4 + (period.dt.month() - 1) // 3).alias("quarter_index")
        )
        .sort(["instrument_id", "fiscal_period_end"], descending=[False, True])
        .group_by("instrument_id", maintain_order=True)
        .head(4)
    )
    summary = latest_four.group_by("instrument_id", maintain_order=True).agg(
        pl.len().alias("n_quarters"),
        (pl.col("quarter_index").max() - pl.col("quarter_index").min()).alias("quarter_span"),
        pl.col("net_profit_paise").null_count().alias("null_profit"),
        pl.col("net_profit_paise").sum().alias("ttm_net_profit_paise"),
        pl.col("book_equity_paise").null_count().alias("null_book"),
        pl.col("book_equity_paise").sum().alias("sum_book_paise"),
        period.first().alias("latest_period_end"),
        pl.col("book_equity_paise").first().alias("latest_book_paise"),
        pl.col("total_debt_paise").first().alias("latest_debt_paise"),
        pl.col("shares_outstanding").first().alias("shares_outstanding"),
        pl.col("available_at_utc").first().alias("latest_available_at_utc"),
        pl.col("available_at_utc").max().alias("ttm_available_at_utc"),
    )
    return {row["instrument_id"]: row for row in summary.iter_rows(named=True)}


def compute_observations(
    *,
    as_of_date: date,
    decision_time: datetime,
    prices: PriceMatrix,
    fundamentals: pl.DataFrame,
    dataset_id: str,
    lags: LagConfig,
    factors: FactorConfig,
    source: str,
) -> FactorComputation:
    """All descriptors for all instruments as of ``decision_time`` on ``as_of_date``.

    ``fundamentals`` must already be the point-in-time view (``DataProvider.fundamentals_as_of``).
    The returned set is validated, which includes the look-ahead check
    ``available_at <= as_of`` on every non-missing observation.
    """
    calendar = prices.calendar
    t = calendar.index_of(as_of_date)
    as_of_naive = to_naive_utc(decision_time)
    as_of_text = iso_utc(decision_time)
    close_time = to_naive_utc(calendar.close_time_utc(t))
    summary = summarise_fundamentals(fundamentals)
    rows: List[Dict[str, Any]] = []
    market_caps: Dict[str, int] = {}

    def emit(
        instrument: str,
        factor_id: str,
        value: Optional[float],
        available_at: Optional[datetime],
        reason: Optional[str],
    ) -> None:
        definition = fd.DEFINITIONS_BY_ID[factor_id]
        ok = reason is None
        rows.append(
            {
                "observation_id": stable_id(
                    "obs", dataset_id, factor_id, definition.version, instrument, as_of_text
                ),
                "instrument_id": instrument,
                "factor_id": factor_id,
                "factor_version": definition.version,
                "as_of_utc": as_of_naive,
                "value": value if ok else None,
                "unit": definition.unit,
                "available_at_utc": available_at if ok else None,
                "status": STATUS_OK if ok else STATUS_MISSING,
                "missing_reason": reason,
                "source": source,
            }
        )

    # --- price-only descriptors, vectorised across instruments ---------------------------------
    momentum, momentum_ok, momentum_time = _momentum(prices, t, factors)
    volatility, volatility_ok, volatility_last = _volatility(prices, t, factors)

    for col, instrument in enumerate(prices.instruments):
        has_close = bool(prices.has_price[t, col])
        close = int(prices.close_paise[t, col])
        facts = summary.get(instrument)

        # Shared preconditions for anything that reads fundamentals.
        fundamentals_reason: Optional[str] = None
        if facts is None:
            fundamentals_reason = fd.REASON_NO_FUNDAMENTALS
        elif (as_of_date - facts["latest_period_end"]).days > lags.max_fundamental_age_days:
            fundamentals_reason = fd.REASON_STALE_FUNDAMENTALS

        ttm_reason = fundamentals_reason
        if ttm_reason is None and facts is not None:
            if facts["n_quarters"] < 4 or facts["quarter_span"] != 3:
                ttm_reason = fd.REASON_INCOMPLETE_TTM
            elif facts["null_profit"]:
                ttm_reason = fd.REASON_NULL_INPUT

        market_cap: Optional[int] = None
        cap_reason = fundamentals_reason
        if cap_reason is None and facts is not None:
            if not has_close:
                cap_reason = fd.REASON_NO_PRICE
            elif facts["shares_outstanding"] is None:
                cap_reason = fd.REASON_NULL_INPUT
            else:
                market_cap = close * int(facts["shares_outstanding"])
                if market_cap <= 0:
                    market_cap, cap_reason = None, fd.REASON_NON_POSITIVE_MARKET_CAP
        if market_cap is not None:
            market_caps[instrument] = market_cap

        # Only read on branches where ``facts`` exists (every emit below is guarded).
        latest_time: Any = facts["latest_available_at_utc"] if facts else None
        ttm_time: Any = facts["ttm_available_at_utc"] if facts else None

        # earnings_yield
        reason = ttm_reason or cap_reason
        if reason is None and facts is not None and market_cap is not None:
            emit(
                instrument,
                "earnings_yield",
                facts["ttm_net_profit_paise"] / market_cap,
                max(ttm_time, close_time),
                None,
            )
        else:
            emit(instrument, "earnings_yield", None, None, reason)

        # book_to_price
        reason = fundamentals_reason
        if reason is None and facts is not None:
            if facts["latest_book_paise"] is None:
                reason = fd.REASON_NULL_INPUT
            elif facts["latest_book_paise"] <= 0:
                reason = fd.REASON_NON_POSITIVE_BOOK
            else:
                reason = cap_reason
        if reason is None and facts is not None and market_cap is not None:
            emit(
                instrument,
                "book_to_price",
                facts["latest_book_paise"] / market_cap,
                max(latest_time, close_time),
                None,
            )
        else:
            emit(instrument, "book_to_price", None, None, reason)

        # momentum_12_1
        if momentum_ok[col]:
            emit(instrument, "momentum_12_1", float(momentum[col]), momentum_time, None)
        else:
            emit(instrument, "momentum_12_1", None, None, fd.REASON_INSUFFICIENT_HISTORY)

        # return_on_equity
        reason = ttm_reason
        if reason is None and facts is not None:
            if facts["null_book"]:
                reason = fd.REASON_NULL_INPUT
            elif facts["sum_book_paise"] <= 0:
                reason = fd.REASON_NON_POSITIVE_BOOK
        if reason is None and facts is not None:
            mean_book = facts["sum_book_paise"] / 4
            emit(
                instrument,
                "return_on_equity",
                facts["ttm_net_profit_paise"] / mean_book,
                ttm_time,
                None,
            )
        else:
            emit(instrument, "return_on_equity", None, None, reason)

        # low_leverage
        reason = fundamentals_reason
        if reason is None and facts is not None:
            if facts["latest_book_paise"] is None or facts["latest_debt_paise"] is None:
                reason = fd.REASON_NULL_INPUT
            elif facts["latest_book_paise"] <= 0:
                reason = fd.REASON_NON_POSITIVE_BOOK
        if reason is None and facts is not None:
            emit(
                instrument,
                "low_leverage",
                -(facts["latest_debt_paise"] / facts["latest_book_paise"]),
                latest_time,
                None,
            )
        else:
            emit(instrument, "low_leverage", None, None, reason)

        # small_size
        if cap_reason is None and market_cap is not None:
            emit(
                instrument,
                "small_size",
                -math.log(market_cap / 100),
                max(latest_time, close_time),
                None,
            )
        else:
            emit(instrument, "small_size", None, None, cap_reason)

        # low_volatility
        if volatility_ok[col]:
            emit(
                instrument,
                "low_volatility",
                float(-volatility[col]),
                to_naive_utc(calendar.close_time_utc(int(volatility_last[col]))),
                None,
            )
        else:
            emit(instrument, "low_volatility", None, None, fd.REASON_INSUFFICIENT_HISTORY)

    frame = pl.DataFrame(rows, schema=OBSERVATION_FRAME_SCHEMA)
    observations = FactorObservationSet(
        as_of=to_aware_utc(as_of_naive), dataset_id=dataset_id, frame=frame
    ).validate()
    return FactorComputation(observations=observations, market_cap_paise=market_caps)


def _momentum(prices: PriceMatrix, t: int, cfg: FactorConfig) -> Any:
    """close[t - skip] / close[t - lookback] - 1; both closes must exist on those sessions."""
    n = len(prices.instruments)
    start, end = t - cfg.momentum_lookback_sessions, t - cfg.momentum_skip_sessions
    if start < 0:
        return np.zeros(n), np.zeros(n, dtype=bool), None
    ok = prices.has_price[start] & prices.has_price[end]
    values = np.zeros(n)
    values[ok] = prices.close_paise[end, ok] / prices.close_paise[start, ok] - 1.0
    return values, ok, to_naive_utc(prices.calendar.close_time_utc(end))


def _volatility(prices: PriceMatrix, t: int, cfg: FactorConfig) -> Any:
    """Annualised stdev of daily log returns over the trailing window ending at ``t``."""
    n = len(prices.instruments)
    start = max(0, t - cfg.volatility_window_sessions)
    has = prices.has_price[start : t + 1]
    close = prices.close_paise[start : t + 1].astype(float)
    if has.shape[0] < 2:
        return np.zeros(n), np.zeros(n, dtype=bool), np.zeros(n, dtype=int)
    valid = has[1:] & has[:-1]
    returns = np.full(valid.shape, np.nan)
    np.log(close[1:] / np.where(valid, close[:-1], 1.0), out=returns, where=valid)
    counts = valid.sum(axis=0)
    ok = counts >= cfg.volatility_min_observations
    values = np.zeros(n)
    if ok.any():
        values[ok] = np.nanstd(returns[:, ok], axis=0, ddof=1) * math.sqrt(ANNUALISATION_SESSIONS)
    # Row (in calendar indices) of the last session whose close entered a return.
    last_valid = start + valid.shape[0] - np.argmax(valid[::-1], axis=0)
    return values, ok, last_valid
