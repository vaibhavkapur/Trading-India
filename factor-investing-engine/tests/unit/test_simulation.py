"""Execution arithmetic and the simulation loop, checked on hand-made markets."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import polars as pl
import pytest

from builders import (
    AS_OF,
    make_tables,
    observation_set,
    price_matrix,
    quarter_row,
    ranking_of,
    universe_of,
    weekdays,
    write_and_load,
)
from factor_engine.adapters.cost_schedule import parse_cost_schedule
from factor_engine.adapters.fixture_generator import cost_schedule
from factor_engine.config import EngineConfig, Settings
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import SIDE_BUY, SIDE_SELL, PortfolioWeights, Rebalance
from factor_engine.domain.costs import CostModel
from factor_engine.domain.money import PPM
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.observability import Deadline, Metrics
from factor_engine.services import universe as universe_rules
from factor_engine.services.pipeline import Context, build_context, simulate
from factor_engine.services.signals import Signal
from factor_engine.services.simulation import (
    REASON_NO_EXECUTION_PRICE,
    SimulationResult,
    _Book,
    _execute,
    rebalance_schedule,
    simulation_window,
)

COSTS = parse_cost_schedule(cost_schedule())
FREE = COSTS.with_multiplier(Decimal(0))

# --- one execution -----------------------------------------------------------------------------

EXEC_DAYS = weekdays(date(2021, 6, 29), 3)  # 29 June, 30 June (signal), 1 July (execution)


def execute(
    closes: Mapping[str, List[Optional[int]]],
    weights_ppm: Dict[str, int],
    *,
    cash: int,
    held: Optional[Dict[str, int]] = None,
    cost_model: CostModel = FREE,
    lots: Optional[Dict[str, int]] = None,
) -> Any:
    """Trade a book toward ``weights_ppm`` at the close of 1 July 2021."""
    sectors = {name: "X" for name in closes}
    tables = make_tables(
        days=EXEC_DAYS,
        instrument_specs={
            name: {"sector": "X", "lot_size": (lots or {}).get(name, 1)} for name in closes
        },
        closes=closes,
    )
    prices = price_matrix(tables)
    column_of = {name: col for col, name in enumerate(prices.instruments)}
    book = _Book(cash)
    book.shares = {column_of[name]: quantity for name, quantity in (held or {}).items()}
    signal = Signal(
        signal_date=EXEC_DAYS[1],
        decision_time=AS_OF,
        universe=universe_of(sectors),
        observations=observation_set({name: {} for name in closes}),
        market_cap_paise={},
        ranking=ranking_of(sorted(closes), sectors),
    )
    portfolio = PortfolioWeights(
        portfolio_id="pf_hand_made",
        as_of=AS_OF,
        universe_snapshot_id=signal.universe.snapshot_id,
        weights_ppm=weights_ppm,
        cash_ppm=PPM - sum(weights_ppm.values()),
        sectors=sectors,
        name_cap_ppm=PPM,
        sector_cap_ppm=PPM,
    ).validate()
    rebalance = _execute(
        book=book,
        t=2,
        signal=signal,
        portfolio=portfolio,
        prices=prices,
        cost_model=cost_model,
        column_of=column_of,
        lot_of=[(lots or {}).get(name, 1) for name in prices.instruments],
    )
    holdings = {prices.instruments[col]: quantity for col, quantity in book.shares.items()}
    return rebalance, holdings, book.cash


def test_execution_without_costs_buys_exact_share_counts() -> None:
    rebalance, holdings, cash = execute(
        {"A": [10_000] * 3, "B": [25_000] * 3},
        {"A": 500_000, "B": 500_000},
        cash=100_000_000,  # INR 10,00,000
    )
    assert holdings == {"A": 5_000, "B": 2_000} and cash == 0
    assert rebalance.nav_pre_paise == rebalance.nav_post_paise == 100_000_000
    assert rebalance.buy_notional_paise == 100_000_000 and rebalance.sell_notional_paise == 0
    assert rebalance.turnover_ppm == 500_000  # one-way: half of traded notional over NAV
    assert rebalance.total_cost_paise == 0 and rebalance.skipped == ()
    assert rebalance.execution_mode == "simulated"
    assert (rebalance.signal_date, rebalance.execution_date) == (EXEC_DAYS[1], EXEC_DAYS[2])


def test_execution_with_costs_reserves_cash_for_them() -> None:
    rebalance, holdings, cash = execute(
        {"A": [10_000] * 3, "B": [25_000] * 3},
        {"A": 500_000, "B": 500_000},
        cash=100_000_000,
        cost_model=COSTS,
    )
    # Buying INR 5,00,000 of each would cost 127,029 paise per fill (see test_costs for the
    # rates), leaving cash 254,058 paise short. Holding that much back makes 99,745,942
    # investable: 49,872,971 per name -> 4,987 shares of A and 1,994 of B.
    assert holdings == {"A": 4_987, "B": 1_994}
    by_name = {t.instrument_id: t for t in rebalance.trades}
    assert by_name["A"].notional_paise == 49_870_000 and by_name["B"].notional_paise == 49_850_000
    assert by_name["A"].costs_paise == {
        "brokerage": 14_961,
        "stt": 49_870,
        "exchange_txn": 1_496,  # 1,496.1
        "sebi_fee": 50,  # 49.87
        "stamp_duty": 7_481,  # 7,480.5 rounds half-up
        "gst": 2_971,  # 18% of 16,507 = 2,971.26
        "slippage": 49_870,
    }
    assert by_name["A"].total_cost_paise == 126_699 and by_name["B"].total_cost_paise == 126_649
    assert rebalance.total_cost_paise == 253_348
    assert cash == 100_000_000 - 49_870_000 - 49_850_000 - 253_348 == 26_652
    assert rebalance.nav_post_paise == 100_000_000 - 253_348
    assert rebalance.costs_paise["stamp_duty"] == 7_481 + 7_478


def test_execution_sells_and_buys_toward_the_target() -> None:
    rebalance, holdings, cash = execute(
        {"A": [10_000, 10_000, 12_000], "B": [25_000] * 3},
        {"B": 1_000_000},
        cash=0,
        held={"A": 5_000, "B": 2_000},
        cost_model=COSTS,
    )
    assert rebalance.nav_pre_paise == 5_000 * 12_000 + 2_000 * 25_000 == 110_000_000
    sides = {t.instrument_id: (t.side, t.quantity) for t in rebalance.trades}
    assert sides["A"] == (SIDE_SELL, 5_000)
    assert sides["B"][0] == SIDE_BUY and 2_380 <= sides["B"][1] < 2_400  # 2,400 before costs
    assert set(holdings) == {"B"} and holdings["B"] == 2_000 + sides["B"][1]
    assert 0 <= cash < 25_000 + 30_000  # less than one share of B plus the funding step
    assert rebalance.nav_post_paise == rebalance.nav_pre_paise - rebalance.total_cost_paise
    assert rebalance.cash_post_paise == cash
    assert isinstance(rebalance.validate(), Rebalance)


def test_execution_rounds_down_to_whole_lots() -> None:
    _, holdings, cash = execute(
        {"A": [10_300] * 3}, {"A": 1_000_000}, cash=100_000_000, lots={"A": 50}
    )
    # 100,000,000 / 10,300 = 9,708.7 shares -> 9,700 in lots of 50.
    assert holdings == {"A": 9_700} and cash == 100_000_000 - 9_700 * 10_300 == 90_000


def test_instruments_without_a_price_on_the_execution_date_are_not_traded() -> None:
    rebalance, holdings, cash = execute(
        {"A": [10_000] * 3, "B": [25_000, 25_000, None], "C": [10_000, 10_000, None]},
        {"A": 500_000, "B": 500_000},
        cash=99_000_000,
        held={"C": 100},  # to be sold, but it did not trade either
    )
    assert rebalance.nav_pre_paise == 100_000_000  # C is valued at its last close
    assert holdings == {"A": 5_000, "C": 100} and cash == 49_000_000
    assert rebalance.skipped == (
        ("B", REASON_NO_EXECUTION_PRICE),
        ("C", REASON_NO_EXECUTION_PRICE),
    )
    assert [t.instrument_id for t in rebalance.trades] == ["A"]
    assert rebalance.to_dict()["skipped"][0] == {
        "instrument_id": "B",
        "reason": REASON_NO_EXECUTION_PRICE,
    }


# --- the simulation loop on a small market -----------------------------------------------------

N_SESSIONS = 90
DAYS = weekdays(date(2021, 6, 1), N_SESSIONS)
NAMES = [f"I{i}" for i in range(10)]
SIGNAL_INDICES = [21, 43, 65, 87]  # last sessions of June, July, August and September 2021
SUSPENDED = range(40, 51)  # I9 does not trade on these sessions
QUARTERS = [date(2020, 6, 30), date(2020, 9, 30), date(2020, 12, 31), date(2021, 3, 31)]


def trend(i: int) -> List[Optional[int]]:
    """A steady trend that is stronger for higher ``i``, plus a small deterministic wiggle.
    Every close is a multiple of the 5-paise tick."""
    return [
        10_000 + 1_000 * i + 5 * (3 * i - 10) * t + 5 * ((t * (i + 3)) % 4)
        for t in range(N_SESSIONS)
    ]


def mini_config(**overrides: Any) -> EngineConfig:
    raw: Dict[str, Any] = {
        "config_version": 1,
        "universe": {
            "min_listing_sessions": 10,
            "liquidity_window_sessions": 5,
            "min_median_traded_value_inr": "1000",
            "min_price_inr": "1",
        },
        "factors": {
            "momentum_lookback_sessions": 10,
            "momentum_skip_sessions": 2,
            "volatility_window_sessions": 10,
            "volatility_min_observations": 5,
            # Rank on momentum alone so the expected order is obvious: I9 first, I0 last.
            "group_weights": {g: float(g == "momentum") for g in fd.FACTOR_GROUPS},
        },
        "ranking": {"neutralization": "universe", "min_factors_present": 1},
        "portfolio": {
            "top_n": 4,
            "buffer_rank": 4,
            "weighting": "rank_linear",
            "name_cap": "0.4",
            "sector_cap": "1",
            "turnover_cap": "1",
        },
        "simulation": {"initial_capital_inr": "1000000"},
    }
    config = EngineConfig.from_mapping(raw)
    return config.with_overrides(overrides) if overrides else config


@pytest.fixture(scope="module")
def market_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    closes = {name: trend(i) for i, name in enumerate(NAMES)}
    for t in SUSPENDED:
        closes["I9"][t] = None
    tables = make_tables(
        days=DAYS,
        instrument_specs={
            name: {"sector": "ALPHA" if i % 2 == 0 else "BETA"} for i, name in enumerate(NAMES)
        },
        closes=closes,
        fundamental_rows=[quarter_row(name, period) for name in NAMES for period in QUARTERS],
    )
    directory = tmp_path_factory.mktemp("mini_market")
    write_and_load(directory, tables)
    return directory


def context_for(market_dir: Path, config: EngineConfig) -> Context:
    return build_context(Settings(fixtures_dir=str(market_dir)), config, Metrics())


@pytest.fixture(scope="module")
def context(market_dir: Path) -> Context:
    return context_for(market_dir, mini_config())


@pytest.fixture(scope="module")
def result(context: Context) -> SimulationResult:
    return simulate(context, context.config)


def shares_after(result: SimulationResult, upto: int) -> Dict[str, int]:
    """Holdings after the first ``upto`` rebalances, rebuilt from the trade list."""
    held: Dict[str, int] = {}
    for rebalance in result.rebalances[:upto]:
        for trade in rebalance.trades:
            sign = 1 if trade.side == SIDE_BUY else -1
            held[trade.instrument_id] = held.get(trade.instrument_id, 0) + sign * trade.quantity
    return {name: quantity for name, quantity in sorted(held.items()) if quantity}


def test_signals_at_month_end_and_fills_on_the_next_session(result: SimulationResult) -> None:
    assert [s.signal_date for s in result.signals] == [DAYS[i] for i in SIGNAL_INDICES]
    assert [r.execution_date for r in result.rebalances] == [DAYS[i + 1] for i in SIGNAL_INDICES]
    for signal, rebalance in zip(result.signals, result.rebalances):
        assert rebalance.signal_date == signal.signal_date
        assert rebalance.decision_time == signal.decision_time
        assert rebalance.decision_time.date() == signal.signal_date  # 15:30 IST = 10:00 UTC
    # The last session (4 October) is a month-end in the calendar but has no session after
    # it to execute on, so it produces no signal.
    assert result.first_execution_date == DAYS[22]


def test_nav_series_starts_as_cash_and_covers_every_session(result: SimulationResult) -> None:
    nav = result.nav
    assert nav["trade_date"].to_list() == DAYS[21:]
    first = nav.row(0, named=True)
    assert first["nav_paise"] == first["cash_paise"] == 100_000_000 and first["positions"] == 0
    assert nav.filter(pl.col("trade_date") == DAYS[22])["positions"].item() == 4
    for rebalance in result.rebalances:
        row = nav.filter(pl.col("trade_date") == rebalance.execution_date).row(0, named=True)
        assert row["nav_paise"] == rebalance.nav_post_paise
        assert row["cash_paise"] == rebalance.cash_post_paise


def test_first_rebalance_buys_the_momentum_leaders(result: SimulationResult) -> None:
    ranked = result.signals[0].ranking.ranked_ids()
    assert ranked == NAMES[::-1]  # I9 has the strongest trend
    portfolio = result.portfolios[0]
    # Rank-linear 4:3:2:1 on four names with a 40% cap needs no redistribution.
    assert portfolio.weights_ppm == {"I9": 400_000, "I8": 300_000, "I7": 200_000, "I6": 100_000}
    first = result.rebalances[0]
    assert {t.instrument_id for t in first.trades} == {"I6", "I7", "I8", "I9"}
    for trade in first.trades:
        achieved = trade.notional_paise / first.nav_pre_paise
        assert achieved == pytest.approx(
            portfolio.weights_ppm[trade.instrument_id] / PPM, abs=0.003
        )
    assert 0 <= first.cash_post_paise < 100_000  # under INR 1,000 left uninvested


def test_nav_reconciles_exactly_with_price_pnl_and_costs(result: SimulationResult) -> None:
    total_costs = sum(r.total_cost_paise for r in result.rebalances)
    total_pnl = sum(a.price_pnl_paise for a in result.attributions)
    final_nav = result.nav["nav_paise"][-1]
    assert total_costs > 0
    assert final_nav == result.initial_capital_paise + total_pnl - total_costs

    periods = [(a.period_start, a.period_end) for a in result.attributions]
    assert periods == [
        (DAYS[22], DAYS[44]),
        (DAYS[44], DAYS[66]),
        (DAYS[66], DAYS[88]),
        (DAYS[88], DAYS[89]),
    ]
    for attribution, rebalance in zip(result.attributions, result.rebalances):
        assert attribution.residual_paise == 0
        assert attribution.nav_before_costs_paise == rebalance.nav_pre_paise
        assert attribution.cost_paise == rebalance.total_cost_paise
        assert attribution.cost_by_component_paise == rebalance.costs_paise
        assert sum(attribution.pnl_by_sector_paise.values()) == attribution.price_pnl_paise
    for earlier, later in zip(result.attributions, result.rebalances[1:]):
        assert earlier.nav_end_paise == later.nav_pre_paise  # periods chain without gaps
    # The builder's benchmark level is 1000 + session index.
    assert result.attributions[0].benchmark_return == pytest.approx(1044 / 1022 - 1)
    assert result.attributions[0].active_return == pytest.approx(
        result.attributions[0].net_return - (1044 / 1022 - 1)
    )


def test_period_pnl_matches_a_recomputation_from_trades_and_prices(
    result: SimulationResult, context: Context
) -> None:
    prices = context.prices
    for k, attribution in enumerate(result.attributions):
        start = context.calendar.index_of(attribution.period_start)
        end = context.calendar.index_of(attribution.period_end)
        expected = {
            name: quantity
            * int(
                prices.last_close_paise[end, prices.column(name)]
                - prices.last_close_paise[start, prices.column(name)]
            )
            for name, quantity in shares_after(result, k + 1).items()
        }
        assert attribution.pnl_by_instrument_paise == expected


def test_suspended_holding_is_carried_frozen_and_valued_at_its_last_close(
    result: SimulationResult, context: Context
) -> None:
    stale_days = result.nav.filter(pl.col("stale_positions") > 0)
    assert stale_days["trade_date"].to_list() == [DAYS[t] for t in SUSPENDED]
    assert set(stale_days["stale_positions"].to_list()) == {1}
    assert context.metrics.counters["valuation.stale_position_days"] == len(SUSPENDED)

    # Decision on 30 July (session 43): I9 has no price, so it is outside the universe and
    # unranked, yet still held. It is carried as frozen and its weight is not counted
    # against the name cap.
    signal, portfolio, prior = result.signals[1], result.portfolios[1], result.priors[1]
    # (Four sessions without a trade also put its median traded value at zero.)
    assert signal.universe.exclusions["I9"] == (
        universe_rules.REASON_NO_PRICE,
        universe_rules.REASON_LOW_LIQUIDITY,
    )
    assert "I9" not in signal.ranking.ranked_ids()
    assert prior.frozen == frozenset({"I9"})
    assert portfolio.diagnostics["frozen"] == ["I9"]
    assert portfolio.weights_ppm["I9"] == round(prior.weights["I9"] * PPM)
    assert portfolio.weights_ppm["I9"] > portfolio.name_cap_ppm  # it outgrew the 40% cap
    assert portfolio.cap_exempt_instruments == ("I9",)
    assert set(portfolio.weights_ppm) == {"I5", "I6", "I7", "I8", "I9"}  # I5 takes a slot

    # Execution on 2 August (session 44): I9 still has no price and is not traded.
    second = result.rebalances[1]
    assert "I9" not in {t.instrument_id for t in second.trades}
    assert all(reason == REASON_NO_EXECUTION_PRICE for _, reason in second.skipped)
    assert {name for name, _ in second.skipped} <= {"I9"}
    assert shares_after(result, 2)["I9"] == shares_after(result, 1)["I9"]

    # By the end of August it trades again, returns to the top four, and I5 is sold.
    assert result.priors[2].frozen == frozenset()
    assert set(result.portfolios[2].weights_ppm) == {"I6", "I7", "I8", "I9"}
    sold = {t.instrument_id: t for t in result.rebalances[2].trades if t.side == SIDE_SELL}
    assert sold["I5"].quantity == shares_after(result, 2)["I5"]
    assert "I5" not in shares_after(result, 3)


def test_simulation_is_deterministic(market_dir: Path, result: SimulationResult) -> None:
    fresh = context_for(market_dir, mini_config())
    again = simulate(fresh, fresh.config)
    assert again.nav.equals(result.nav)
    assert [r.rebalance_id for r in again.rebalances] == [r.rebalance_id for r in result.rebalances]
    assert [r.to_dict() for r in again.rebalances] == [r.to_dict() for r in result.rebalances]


def test_costs_only_ever_reduce_nav(market_dir: Path, result: SimulationResult) -> None:
    config = mini_config(**{"simulation.cost_multiplier": "0"})
    gross = simulate(context_for(market_dir, config), config)
    assert all(r.total_cost_paise == 0 for r in gross.rebalances)
    assert all(r.nav_pre_paise == r.nav_post_paise for r in gross.rebalances)
    assert gross.nav["nav_paise"][-1] > result.nav["nav_paise"][-1]
    doubled_config = mini_config(**{"simulation.cost_multiplier": "2"})
    doubled = simulate(context_for(market_dir, doubled_config), doubled_config)
    assert doubled.rebalances[0].total_cost_paise > result.rebalances[0].total_cost_paise
    assert doubled.nav["nav_paise"][-1] < result.nav["nav_paise"][-1]


def test_turnover_cap_limits_each_rebalance_after_the_first(
    market_dir: Path, result: SimulationResult
) -> None:
    assert max(r.turnover_ppm for r in result.rebalances[1:]) > 50_000  # uncapped baseline
    config = mini_config(**{"portfolio.turnover_cap": "0.05"})
    capped = simulate(context_for(market_dir, config), config)
    assert capped.rebalances[0].turnover_ppm > 490_000  # initial funding is exempt
    for portfolio, rebalance in zip(capped.portfolios[1:], capped.rebalances[1:]):
        assert not portfolio.diagnostics["turnover_cap_relaxed"]
        assert portfolio.diagnostics["planned_turnover"] <= 0.05
        # Realised turnover can differ from the plan only through the one-session price move
        # between decision and fill, and whole-share rounding.
        assert rebalance.turnover_ppm <= 55_000


def test_simulation_window_and_schedule(context: Context) -> None:
    prices = context.prices
    assert simulation_window(prices, mini_config()) == (0, N_SESSIONS - 1)
    assert rebalance_schedule(prices, mini_config()) == SIGNAL_INDICES

    late_start = mini_config(**{"simulation.start_date": DAYS[30].isoformat()})
    assert rebalance_schedule(prices, late_start) == [43, 65, 87]

    # An end date on a weekend resolves to the last session before it.
    friday = next(i for i in range(60, 70) if DAYS[i].weekday() == 4)
    weekend_end = mini_config(
        **{"simulation.end_date": (DAYS[friday] + timedelta(days=1)).isoformat()}
    )
    assert simulation_window(prices, weekend_end) == (0, friday)
    # A signal needs an execution session inside the window.
    ends_on_signal = mini_config(**{"simulation.end_date": DAYS[65].isoformat()})
    assert rebalance_schedule(prices, ends_on_signal) == [21, 43]
    ends_on_fill = mini_config(**{"simulation.end_date": DAYS[66].isoformat()})
    assert rebalance_schedule(prices, ends_on_fill) == [21, 43, 65]


def test_windowed_simulation_stops_at_the_end_date(market_dir: Path) -> None:
    config = mini_config(**{"simulation.end_date": DAYS[70].isoformat()})
    windowed = simulate(context_for(market_dir, config), config)
    assert windowed.nav["trade_date"][-1] == DAYS[70]
    assert len(windowed.rebalances) == 3
    assert windowed.attributions[-1].period_end == DAYS[70]


def test_history_too_short_for_the_warm_up_is_stale_input(context: Context) -> None:
    needs_a_year = mini_config(
        **{
            "factors.momentum_lookback_sessions": 252,
            "factors.momentum_skip_sessions": 21,
        }
    )
    with pytest.raises(EngineError) as excinfo:
        rebalance_schedule(context.prices, needs_a_year)
    assert excinfo.value.code is ErrorCode.STALE_INPUT
    assert excinfo.value.details["sessions_available"] == N_SESSIONS


def test_deadline_stops_the_simulation(context: Context) -> None:
    ticks = iter(range(10_000))
    deadline = Deadline(5.0, clock=lambda: float(next(ticks)))  # each check is "one second"
    with pytest.raises(EngineError) as excinfo:
        simulate(context, context.config, deadline)
    assert excinfo.value.code is ErrorCode.DEADLINE_EXCEEDED
    assert excinfo.value.details == {"stage": "simulation", "deadline_seconds": 5.0}
