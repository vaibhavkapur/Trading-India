"""Rebalance simulation with costs (milestone M4).

Timeline for each rebalance:

* **Signal date** (last session of a month), at the decision time: build the universe, factor
  observations, ranking and target weights using only information public by then.
* **Execution date** (``execution_lag_sessions`` later, default the next session): trade at
  that session's close in whole shares, paying itemised costs from cash.

Holdings are integer shares and cash is integer paise, so every identity is exact:
cash moves by sells - buys - costs, NAV across a rebalance falls by exactly the costs, and
NAV between rebalances moves by exactly the sum of per-instrument price P&L.

An instrument with no price on a valuation day is carried at its last close and counted as
stale. An instrument with no price on an execution day is not traded; the skip is recorded.
Fills are simulated. Nothing is sent to any broker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
import polars as pl

from factor_engine.config import EngineConfig
from factor_engine.domain.contracts import (
    SIDE_BUY,
    SIDE_SELL,
    Attribution,
    PortfolioWeights,
    Rebalance,
    Trade,
)
from factor_engine.domain.costs import CostModel
from factor_engine.domain.money import PPM, stable_id
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.observability import Deadline, Metrics
from factor_engine.services.market_data import PriceMatrix
from factor_engine.services.portfolio import PriorHoldings, construct_portfolio
from factor_engine.services.signals import Signal, SignalEngine

REASON_NO_EXECUTION_PRICE = "NO_PRICE_ON_EXECUTION_DATE"
_MAX_FUNDING_PASSES = 25


@dataclass(frozen=True)
class SimulationResult:
    config: EngineConfig
    initial_capital_paise: int
    nav: pl.DataFrame
    signals: Tuple[Signal, ...]
    priors: Tuple[PriorHoldings, ...]
    portfolios: Tuple[PortfolioWeights, ...]
    rebalances: Tuple[Rebalance, ...]
    attributions: Tuple[Attribution, ...]

    @property
    def first_execution_date(self) -> date:
        return self.rebalances[0].execution_date


def simulation_window(prices: PriceMatrix, config: EngineConfig) -> Tuple[int, int]:
    """First and last calendar index the simulation may touch (inclusive)."""
    calendar = prices.calendar
    first, last = 0, len(calendar) - 1
    if config.simulation.start is not None:
        first = calendar.first_index_on_or_after(config.simulation.start)
    if config.simulation.end is not None:
        # Last session on or before the configured end date.
        last = min(last, calendar.first_index_on_or_after(config.simulation.end))
        if calendar.session(last) > config.simulation.end:
            last -= 1
    return first, last


def rebalance_schedule(prices: PriceMatrix, config: EngineConfig) -> List[int]:
    """Calendar indices of signal dates: month-end sessions with enough history before them
    and an execution session after them, inside the configured simulation window."""
    calendar = prices.calendar
    lag = config.lags.execution_lag_sessions
    first, last = simulation_window(prices, config)
    first = max(first, config.factors.warmup_sessions)
    schedule = [i for i in calendar.month_end_indices() if first <= i and i + lag <= last]
    if not schedule:
        raise EngineError(
            ErrorCode.STALE_INPUT,
            "price history does not cover a single rebalance: need the warm-up window before "
            "a month-end signal and an execution session after it",
            {
                "warmup_sessions": config.factors.warmup_sessions,
                "sessions_available": len(calendar),
                "last_session": calendar.session(len(calendar) - 1).isoformat(),
            },
        )
    return schedule


class _Book:
    """Mutable simulation state: integer share holdings by matrix column, and integer cash."""

    def __init__(self, cash_paise: int) -> None:
        self.shares: Dict[int, int] = {}
        self.cash = cash_paise

    def value(self, last_close: np.ndarray) -> int:
        return self.cash + sum(q * int(last_close[col]) for col, q in self.shares.items())


def run_simulation(
    *,
    config: EngineConfig,
    signal_engine: SignalEngine,
    prices: PriceMatrix,
    instruments: pl.DataFrame,
    cost_model: CostModel,
    benchmark_levels: Dict[date, float],
    metrics: Optional[Metrics] = None,
    deadline: Optional[Deadline] = None,
) -> SimulationResult:
    metrics = metrics or Metrics()
    deadline = deadline or Deadline(None)
    calendar = prices.calendar
    lag = config.lags.execution_lag_sessions
    schedule = rebalance_schedule(prices, config)
    signal_set: Set[int] = set(schedule)
    _, end_index = simulation_window(prices, config)

    meta = {row["instrument_id"]: row for row in instruments.iter_rows(named=True)}
    ids = prices.instruments
    sector_of = [meta[i]["sector"] for i in ids]
    lot_of = [int(meta[i]["lot_size"]) for i in ids]
    column_of = {instrument: col for col, instrument in enumerate(ids)}
    benchmark_id = config.data.benchmark_id

    book = _Book(config.simulation.initial_capital_paise)
    pending: Dict[int, Tuple[Signal, PortfolioWeights]] = {}
    signals: List[Signal] = []
    priors: List[PriorHoldings] = []
    portfolios: List[PortfolioWeights] = []
    rebalances: List[Rebalance] = []
    attributions: List[Attribution] = []
    nav_rows: List[Tuple[date, int, int, int, int]] = []
    open_period: Optional[Tuple[int, Rebalance, Dict[int, int]]] = None

    def close_period(end: int) -> None:
        """Attribute NAV movement from the last rebalance up to (before trading on) ``end``."""
        if open_period is None:
            return
        start, opening, held = open_period
        pnl_by_instrument: Dict[str, int] = {}
        pnl_by_sector: Dict[str, int] = {}
        for col, quantity in held.items():
            move = int(prices.last_close_paise[end, col]) - int(prices.last_close_paise[start, col])
            pnl = quantity * move
            pnl_by_instrument[ids[col]] = pnl
            pnl_by_sector[sector_of[col]] = pnl_by_sector.get(sector_of[col], 0) + pnl
        start_level = benchmark_levels.get(calendar.session(start))
        end_level = benchmark_levels.get(calendar.session(end))
        benchmark_return = end_level / start_level - 1.0 if start_level and end_level else None
        attributions.append(
            Attribution(
                attribution_id=stable_id("attr", opening.rebalance_id, calendar.session(end)),
                period_start=calendar.session(start),
                period_end=calendar.session(end),
                nav_before_costs_paise=opening.nav_pre_paise,
                nav_start_paise=opening.nav_post_paise,
                nav_end_paise=book.value(prices.last_close_paise[end]),
                pnl_by_instrument_paise=pnl_by_instrument,
                pnl_by_sector_paise=pnl_by_sector,
                cost_paise=opening.total_cost_paise,
                cost_by_component_paise=opening.costs_paise,
                benchmark_id=benchmark_id,
                benchmark_return=benchmark_return,
            ).validate()
        )

    for t in range(schedule[0], end_index + 1):
        deadline.check("simulation")
        session = calendar.session(t)

        if t in pending:
            close_period(t)
            signal, portfolio = pending.pop(t)
            with metrics.timer("stage.execution"):
                rebalance = _execute(
                    book=book,
                    t=t,
                    signal=signal,
                    portfolio=portfolio,
                    prices=prices,
                    cost_model=cost_model,
                    column_of=column_of,
                    lot_of=lot_of,
                )
            rebalances.append(rebalance)
            open_period = (t, rebalance, dict(book.shares))
            metrics.count("rebalances.executed")
            metrics.count("trades.simulated", len(rebalance.trades))
            metrics.count("trades.skipped_no_price", len(rebalance.skipped))

        stale = sum(1 for col in book.shares if not prices.has_price[t, col])
        metrics.count("valuation.stale_position_days", stale)
        nav_rows.append(
            (session, book.value(prices.last_close_paise[t]), book.cash, len(book.shares), stale)
        )

        if t in signal_set:
            signal = signal_engine.signal(session)
            value = book.value(prices.last_close_paise[t])
            prior = PriorHoldings(
                weights={
                    ids[col]: q * int(prices.last_close_paise[t, col]) / value
                    for col, q in book.shares.items()
                },
                cash=book.cash / value,
                frozen=frozenset(ids[col] for col in book.shares if not prices.has_price[t, col]),
                sectors={ids[col]: sector_of[col] for col in book.shares},
            )
            with metrics.timer("stage.portfolio"):
                portfolio = construct_portfolio(
                    ranking=signal.ranking,
                    universe=signal.universe,
                    prior=prior,
                    cfg=config.portfolio,
                    as_of=signal.decision_time,
                )
            signals.append(signal)
            priors.append(prior)
            portfolios.append(portfolio)
            pending[t + lag] = (signal, portfolio)

    if open_period is not None and open_period[0] < end_index:
        close_period(end_index)

    nav = pl.DataFrame(
        nav_rows,
        schema={
            "trade_date": pl.Date,
            "nav_paise": pl.Int64,
            "cash_paise": pl.Int64,
            "positions": pl.Int64,
            "stale_positions": pl.Int64,
        },
        orient="row",
    )
    return SimulationResult(
        config=config,
        initial_capital_paise=config.simulation.initial_capital_paise,
        nav=nav,
        signals=tuple(signals),
        priors=tuple(priors),
        portfolios=tuple(portfolios),
        rebalances=tuple(rebalances),
        attributions=tuple(attributions),
    )


def _execute(
    *,
    book: _Book,
    t: int,
    signal: Signal,
    portfolio: PortfolioWeights,
    prices: PriceMatrix,
    cost_model: CostModel,
    column_of: Dict[str, int],
    lot_of: List[int],
) -> Rebalance:
    """Trade ``book`` toward ``portfolio`` at the close of session ``t``; mutates ``book``."""
    calendar = prices.calendar
    session = calendar.session(t)
    ids = prices.instruments
    last_close = prices.last_close_paise[t]
    nav_pre = book.value(last_close)
    cash_pre = book.cash
    target = {column_of[i]: ppm for i, ppm in portfolio.weights_ppm.items()}
    columns = sorted(set(book.shares) | set(target))

    # Costs are paid from cash, so slightly less than NAV can be invested. ``reserve`` grows
    # until the post-trade cash balance is non-negative; it converges in a few passes.
    reserve = 0
    for _ in range(_MAX_FUNDING_PASSES):
        investable = nav_pre - reserve
        new_shares: Dict[int, int] = {}
        trades: List[Trade] = []
        skipped: List[Tuple[str, str]] = []
        cash = cash_pre
        for col in columns:
            current = book.shares.get(col, 0)
            ppm = target.get(col, 0)
            if not prices.has_price[t, col]:
                reference = int(last_close[col])
                wanted = (ppm * investable) // (PPM * reference) if reference > 0 else 0
                if wanted != current:
                    skipped.append((ids[col], REASON_NO_EXECUTION_PRICE))
                if current:
                    new_shares[col] = current
                continue
            price = int(prices.close_paise[t, col])
            lot = lot_of[col]
            wanted = (ppm * investable) // (PPM * price) // lot * lot
            delta = wanted - current
            if delta:
                side = SIDE_BUY if delta > 0 else SIDE_SELL
                notional = abs(delta) * price
                costs = cost_model.trade_costs(side, notional, session)
                trades.append(Trade(ids[col], side, abs(delta), price, notional, costs))
                cash += -notional if delta > 0 else notional
                cash -= sum(costs.values())
            if wanted:
                new_shares[col] = wanted
        if cash >= 0:
            break
        # Whole-share rounding can swallow a small increase, so grow at least geometrically.
        reserve = max(2 * reserve, reserve - cash)
    else:
        raise EngineError(
            ErrorCode.RECONCILIATION_BREAK,
            "could not fund the rebalance from available cash",
            {"execution_date": session.isoformat(), "shortfall_paise": -cash},
        )

    book.shares = new_shares
    book.cash = cash
    return Rebalance(
        rebalance_id=stable_id("rb", portfolio.portfolio_id, session.isoformat()),
        portfolio_id=portfolio.portfolio_id,
        signal_date=signal.signal_date,
        decision_time=signal.decision_time,
        execution_date=session,
        nav_pre_paise=nav_pre,
        nav_post_paise=book.value(last_close),
        cash_pre_paise=cash_pre,
        cash_post_paise=cash,
        trades=tuple(trades),
        skipped=tuple(skipped),
    ).validate()
