"""Required scenario: no same-bar lookahead.

A decision made after session D's close may use D's bar, but only a later session's bar
may fill the order. Nothing published after the decision may be visible to it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from equity_backtest.domain.contracts import FillPolicy, OrderType, Side, SimOrder
from equity_backtest.domain.dataset import Dataset
from equity_backtest.domain.pit import PointInTimeView
from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.config import BacktestConfig, ExecutionSettings
from equity_backtest.services.simulator import run_backtest
from equity_backtest.strategies import build_strategy
from equity_backtest.strategy import Strategy
from helpers import (
    A,
    P,
    Scripted,
    bar,
    calendar,
    config,
    d,
    dataset,
    fills_of,
    instrument,
    qty,
    run,
)


def _four_sessions():
    """Jan 2 closes at 120; Jan 3 opens at 130, trades down to 125 and closes there."""
    cal = calendar()
    bars = [
        bar(cal, A, d(1), 100),
        bar(cal, A, d(2), 100, 120),
        bar(cal, A, d(3), 130, 125),
        bar(cal, A, d(4), 125),
    ]
    return dataset(cal, [instrument(A)], bars)


def test_an_order_fills_at_the_next_sessions_open_not_at_the_deciding_close():
    result = run(_four_sessions(), Scripted({d(2): {A: qty(10)}}), config(d(1), d(4)))

    assert fills_of(result) == [("2024-01-03", A, "BUY", 10, P(130))]
    order, fill = result.orders[0].order, result.fills[0]
    assert order.decided_session == d(2)
    assert order.eligible_session == d(3)
    assert order.decision_price_e4 == P(120)  # what the strategy saw, not what it paid
    assert fill.filled_at > order.decided_at
    assert fill.bar_id == f"{A}|2024-01-03|r0"


@pytest.mark.parametrize(
    ("policy", "price"),
    [("next_open", 130), ("next_close", 125), ("next_ohlc4", "127.5")],
)
def test_every_fill_policy_prices_from_the_later_bar(policy, price):
    cfg = config(d(1), d(4), fill_policy=policy)
    result = run(_four_sessions(), Scripted({d(2): {A: qty(10)}}), cfg)

    assert fills_of(result) == [("2024-01-03", A, "BUY", 10, P(price))]


def test_a_longer_execution_lag_moves_the_fill_later():
    cfg = config(d(1), d(4), execution_lag_sessions=2)
    result = run(_four_sessions(), Scripted({d(2): {A: qty(10)}}), cfg)

    assert fills_of(result) == [("2024-01-04", A, "BUY", 10, P(125))]


def test_a_decision_on_the_last_session_cannot_be_filled_and_says_so():
    result = run(_four_sessions(), Scripted({d(4): {A: qty(10)}}), config(d(1), d(4)))

    assert result.fills == ()
    assert [row["reason"] for row in result.rejections] == ["NO_SESSION_LEFT"]


def test_zero_execution_lag_is_refused():
    with pytest.raises(BacktestError) as caught:
        ExecutionSettings(execution_lag_sessions=0)
    assert caught.value.code is ErrorCode.LOOKAHEAD_VIOLATION


def test_an_order_cannot_be_eligible_in_the_session_it_was_decided_in():
    cal = calendar()
    with pytest.raises(BacktestError) as caught:
        SimOrder(
            order_id="O1",
            signal_id="S1",
            instrument_id=A,
            side=Side.BUY,
            qty=1,
            order_type=OrderType.MARKET,
            fill_policy=FillPolicy.NEXT_CLOSE,
            decided_at=cal.close_utc(d(2)),
            decided_session=d(2),
            eligible_session=d(2),
            expires_session=d(2),
            decision_price_e4=P(100),
        )
    assert caught.value.code is ErrorCode.LOOKAHEAD_VIOLATION


def test_the_strategy_sees_the_deciding_bar_but_nothing_later():
    strategy = Scripted({})
    run(_four_sessions(), strategy, config(d(1), d(4)))

    assert strategy.sessions_seen(d(2), A) == [d(1), d(2)]
    assert strategy.closes(d(2), A) == [P(100), P(120)]
    assert strategy.sessions_seen(d(4), A) == [d(1), d(2), d(3), d(4)]


def test_a_bar_published_after_the_decision_is_not_visible_until_the_next_one():
    cal = calendar()
    next_morning = cal.open_utc(d(4)) - timedelta(minutes=45)
    bars = [
        bar(cal, A, d(1), 100),
        bar(cal, A, d(2), 100),
        bar(cal, A, d(3), 100, 150, available_at=next_morning),
        bar(cal, A, d(4), 150),
    ]
    strategy = Scripted({})
    run(dataset(cal, [instrument(A)], bars), strategy, config(d(1), d(4)))

    assert strategy.sessions_seen(d(3), A) == [d(1), d(2)]
    assert strategy.sessions_seen(d(4), A) == [d(1), d(2), d(3), d(4)]


def test_a_decision_made_before_publication_does_not_see_that_sessions_bar():
    strategy = Scripted({})
    cfg = replace(config(d(1), d(4)), decision_delay_minutes=0)  # bars publish at close + 10m
    run(_four_sessions(), strategy, cfg)

    assert strategy.sessions_seen(d(1), A) == []
    assert strategy.sessions_seen(d(3), A) == [d(1), d(2)]


def test_a_correction_is_visible_only_once_it_has_been_published():
    cal = calendar()
    correction_at = cal.open_utc(d(4)) - timedelta(minutes=45)
    bars = [
        bar(cal, A, d(1), 100),
        bar(cal, A, d(2), 100),
        bar(cal, A, d(3), 100, 100),
        bar(cal, A, d(3), 100, 105, revision=1, available_at=correction_at),
        bar(cal, A, d(4), 105),
    ]
    strategy = Scripted({})
    result = run(dataset(cal, [instrument(A)], bars), strategy, config(d(1), d(4)))

    assert strategy.closes(d(3), A)[-1] == P(100)
    assert strategy.seen[d(3)]["history"][A][-1].revision == 0
    assert strategy.closes(d(4), A)[-2:] == [P(105), P(105)]
    assert strategy.seen[d(4)]["history"][A][-2].revision == 1
    assert result.diagnostics["bar_revisions_seen"] == 1


def test_the_view_refuses_to_move_backwards_or_show_a_bar_early():
    cal = calendar()
    view = PointInTimeView([bar(cal, A, d(2), 100)])
    view.advance(cal.close_utc(d(2)) + timedelta(minutes=15))
    with pytest.raises(BacktestError) as caught:
        view.advance(cal.close_utc(d(1)))
    assert caught.value.code is ErrorCode.LOOKAHEAD_VIOLATION


class _Auditor(Strategy):
    """Buys a little of everything and checks every bar it is ever shown."""

    strategy_id = "auditor"

    def __init__(self) -> None:
        super().__init__()
        self.bars_checked = 0
        self.violations: list[str] = []

    def on_decision(self, ctx):
        for iid in ctx.tradable():
            for item in ctx.history(iid):
                self.bars_checked += 1
                if item.session_date > ctx.session_date or item.available_at > ctx.now:
                    self.violations.append(f"{iid} {item.session_date} at {ctx.now}")
        if ctx.decision_number % 20:
            return None
        return {iid: "0.1" for iid in ctx.tradable()[:5] if ctx.history(iid, 1)}


def test_across_the_synthetic_dataset_nothing_from_the_future_is_ever_shown(synthetic):
    auditor = _Auditor()
    cfg = BacktestConfig(
        start_date=date(2023, 1, 2),
        end_date=date(2024, 12, 31),
        initial_cash_e4=P(5_000_000),
        strategy_name="auditor",
    )
    result = run_backtest(synthetic, auditor, cfg)

    assert auditor.bars_checked > 100_000
    assert auditor.violations == []
    by_order = {state.order.order_id: state.order for state in result.orders}
    assert len(result.fills) > 50
    for fill in result.fills:
        order = by_order[fill.order_id]
        assert fill.session_date > order.decided_session
        assert fill.filled_at > order.decided_at


def test_rewriting_the_future_does_not_change_anything_decided_before_it(synthetic):
    cut = date(2023, 9, 29)

    def inflate(item):
        if item.session_date <= cut:
            return item
        return replace(
            item,
            open_e4=item.open_e4 * 3,
            high_e4=item.high_e4 * 3,
            low_e4=item.low_e4 * 3,
            close_e4=item.close_e4 * 3,
            volume=item.volume // 2,
        )

    altered = Dataset.build(
        dataset_id="altered-future",
        source=synthetic.source,
        calendar=synthetic.calendar,
        instruments=synthetic.instruments.values(),
        bars=[inflate(item) for item in synthetic.bars],
        corporate_actions=synthetic.corporate_actions,
        fee_schedules=synthetic.fee_schedules,
        benchmark=synthetic.benchmark,
    )
    assert altered.content_hash != synthetic.content_hash

    cfg = BacktestConfig(
        start_date=date(2023, 1, 2),
        end_date=date(2024, 12, 31),
        initial_cash_e4=P(20_000_000),
        strategy_name="momentum_rotation",
        strategy_params={"lookback": 20, "top_n": 3, "rebalance_every": 5},
        execution=ExecutionSettings(slippage_bps="5", max_participation_rate="0.05"),
    )

    def tables(data):
        strategy = build_strategy(cfg.strategy_name, cfg.strategy_params)
        return run_backtest(data, strategy, cfg).tables()

    original, changed = tables(synthetic), tables(altered)
    until = cut.isoformat()

    def before(rows, key):
        return [row for row in rows if row[key] <= until]

    assert len(before(original["signals"], "decided_session")) > 30
    assert len(before(original["fills"], "session_date")) > 30
    assert before(original["signals"], "decided_session") == before(
        changed["signals"], "decided_session"
    )
    assert before(original["fills"], "session_date") == before(changed["fills"], "session_date")
    assert before(original["equity"], "session_date") == before(changed["equity"], "session_date")
    assert before(original["ledger"], "session_date") == before(changed["ledger"], "session_date")
    # And the future really was different, so the comparison above is not vacuous.
    assert original["equity"][-1] != changed["equity"][-1]
