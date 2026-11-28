"""Required scenario: a holiday has no trading.

Nothing is matched, marked, decided or recorded on a day the calendar says is closed,
and data that claims otherwise is refused.
"""

from __future__ import annotations

from datetime import date

import pytest

from equity_backtest.adapters.synthetic import SyntheticSpec, build_calendar, generate_dataset
from equity_backtest.domain.contracts import ActionType
from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.config import BacktestConfig
from equity_backtest.services.simulator import run_backtest
from equity_backtest.strategies import build_strategy
from helpers import (
    A,
    P,
    Scripted,
    action,
    bar,
    calendar,
    config,
    d,
    dataset,
    fills_of,
    flat_bars,
    instrument,
    qty,
    run,
)

HOLIDAY = d(3)  # a Wednesday


def _holiday_week():
    cal = calendar(holidays={HOLIDAY: "Test holiday"})
    bars = [
        bar(cal, A, d(1), 100),
        bar(cal, A, d(2), 100),
        bar(cal, A, d(4), 110),
        bar(cal, A, d(5), 110),
    ]
    return cal, dataset(cal, [instrument(A)], bars)


def test_the_calendar_skips_the_holiday_and_the_weekend():
    cal, _ = _holiday_week()

    assert cal.sessions(d(1), d(8)) == (d(1), d(2), d(4), d(5), d(8))
    assert cal.is_session(HOLIDAY) is False
    assert cal.closure_reason(HOLIDAY) == "Test holiday"
    assert cal.closure_reason(d(6)) == "weekend"
    assert cal.offset(d(2), 1) == d(4)
    assert cal.sessions_between(d(2), d(8)) == 3


def test_an_order_decided_before_a_holiday_fills_on_the_next_session():
    _, data = _holiday_week()
    result = run(data, Scripted({d(2): {A: qty(10)}}), config(d(1), d(5)))

    assert fills_of(result) == [("2024-01-04", A, "BUY", 10, P(110))]
    assert result.orders[0].order.eligible_session == d(4)


def test_nothing_at_all_is_recorded_on_the_holiday():
    _, data = _holiday_week()
    strategy = Scripted({d(2): {A: qty(10)}})
    result = run(data, strategy, config(d(1), d(5)))

    assert result.sessions == (d(1), d(2), d(4), d(5))
    assert [snapshot.session_date for snapshot in result.snapshots] == list(result.sessions)
    assert HOLIDAY not in strategy.seen  # the strategy was not even asked
    written = [
        value
        for table in result.tables().values()
        for row in table
        for value in row.values()
        if isinstance(value, str)
    ]
    assert any(value.startswith("2024-01-04") for value in written)
    assert not any(value.startswith("2024-01-03") for value in written)


def test_order_lifetime_is_counted_in_sessions_so_a_holiday_does_not_use_it_up():
    cal = calendar(holidays={HOLIDAY: "Test holiday"})
    bars = [
        bar(cal, A, d(1), 100),
        bar(cal, A, d(2), 100),
        bar(cal, A, d(4), 100, volume=0),  # no trading in A on the first eligible session
        bar(cal, A, d(5), 120),
    ]
    data = dataset(cal, [instrument(A)], bars)
    cfg = config(d(1), d(5), order_ttl_sessions=2)
    result = run(data, Scripted({d(2): {A: qty(10)}}), cfg)

    assert result.orders[0].order.expires_session == d(5)
    assert fills_of(result) == [("2024-01-05", A, "BUY", 10, P(120))]
    assert result.diagnostics["order_sessions_without_volume"] == 1


def test_a_bar_dated_on_a_holiday_is_refused():
    cal = calendar(holidays={HOLIDAY: "Test holiday"})
    bars = [bar(cal, A, d(2), 100), bar(cal, A, HOLIDAY, 100)]
    with pytest.raises(BacktestError) as caught:
        dataset(cal, [instrument(A)], bars)

    assert caught.value.code is ErrorCode.INVALID_INPUT
    issue = caught.value.details["issues"][0]
    assert issue["code"] == "BAR_ON_NON_TRADING_DAY"
    assert issue["closure_reason"] == "Test holiday"


def test_a_bar_dated_on_a_weekend_is_refused():
    cal = calendar()
    with pytest.raises(BacktestError) as caught:
        dataset(cal, [instrument(A)], [bar(cal, A, d(6), 100)])

    assert caught.value.details["issues"][0]["code"] == "BAR_ON_NON_TRADING_DAY"
    assert caught.value.details["issues"][0]["closure_reason"] == "weekend"


def test_a_corporate_action_cannot_take_effect_on_a_holiday():
    cal = calendar(holidays={HOLIDAY: "Test holiday"})
    split = action(cal, A, ActionType.SPLIT, HOLIDAY, ratio_num=2, ratio_den=1)
    with pytest.raises(BacktestError) as caught:
        dataset(cal, [instrument(A)], flat_bars(cal, A, [d(1), d(2)], 100), actions=[split])

    assert caught.value.details["issues"][0]["code"] == "ACTION_ON_NON_TRADING_DAY"


def test_a_dividend_due_on_a_holiday_is_paid_on_the_next_session():
    cal = calendar(holidays={HOLIDAY: "Test holiday", d(5): "Second test holiday"})
    bars = flat_bars(cal, A, [d(1), d(2), d(4), d(8)], 100)
    dividend = action(cal, A, ActionType.DIVIDEND, d(4), cash_amount_e4=P(2), pay_date=d(5))
    data = dataset(cal, [instrument(A)], bars, actions=[dividend])
    result = run(data, Scripted({d(1): {A: qty(10)}}), config(d(1), d(8)))

    paid = [entry for entry in result.ledger if entry.kind.value == "DIVIDEND_PAYMENT"]
    assert [(entry.session_date, entry.cash_delta_e4) for entry in paid] == [(d(8), P(20))]
    receivable = {snapshot.session_date: snapshot.receivable_e4 for snapshot in result.snapshots}
    assert receivable == {d(1): 0, d(2): 0, d(4): P(20), d(8): 0}


def test_a_window_with_no_session_is_refused():
    _, data = _holiday_week()
    with pytest.raises(BacktestError) as caught:
        run(data, Scripted({}), config(HOLIDAY, HOLIDAY))
    assert caught.value.code is ErrorCode.CONFIG_INVALID


def test_a_date_outside_the_calendar_version_is_stale_input_not_a_guess():
    cal = calendar(start=d(1), end=d(31))
    data = dataset(cal, [instrument(A)], flat_bars(cal, A, [d(1), d(2)], 100))
    with pytest.raises(BacktestError) as caught:
        run(data, Scripted({}), config(d(1), date(2024, 2, 15)))

    assert caught.value.code is ErrorCode.STALE_INPUT
    assert caught.value.details["valid_to"] == "2024-01-31"


def test_the_calendar_version_is_part_of_the_datasets_identity():
    cal = calendar()
    bars = flat_bars(cal, A, [d(1), d(2)], 100)
    first = dataset(cal, [instrument(A)], bars)
    with_holiday = calendar(holidays={d(10): "Added later"})
    second = dataset(with_holiday, [instrument(A)], bars)

    assert first.content_hash != second.content_hash


def test_the_synthetic_fixture_has_no_activity_on_its_holidays(synthetic):
    cal = synthetic.calendar
    republic_day = date(2023, 1, 26)  # a Thursday
    assert cal.closure_reason(republic_day) == "Republic Day"
    assert all(cal.is_session(item.session_date) for item in synthetic.bars)

    cfg = BacktestConfig(
        start_date=date(2023, 1, 2),
        end_date=date(2023, 12, 29),
        initial_cash_e4=P(5_000_000),
        strategy_name="momentum_rotation",
        strategy_params={"lookback": 5, "top_n": 3, "rebalance_every": 1},
    )
    strategy = build_strategy(cfg.strategy_name, cfg.strategy_params)
    result = run_backtest(synthetic, strategy, cfg)

    assert len(result.fills) > 100
    assert all(cal.is_session(fill.session_date) for fill in result.fills)
    assert all(cal.is_session(entry.session_date) for entry in result.ledger)
    assert republic_day not in {snapshot.session_date for snapshot in result.snapshots}
    assert len(result.snapshots) == len(cal.sessions(cfg.start_date, cfg.end_date))


def test_the_fixture_calendar_is_labelled_as_illustrative():
    cal = build_calendar(date(2023, 1, 2), date(2024, 12, 31))
    assert "not an exchange list" in cal.source
    assert generate_dataset(SyntheticSpec()).calendar.version == cal.version
