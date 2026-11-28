"""Required scenario: delisted instruments are not silently removed.

A delisted instrument stays in the universe for the period it traded, a holding in it is
resolved explicitly and on the record, and a dataset that does not say what happened to
it is refused.
"""

from __future__ import annotations

from datetime import date

import pytest

from equity_backtest.adapters.dataset_io import load_dataset
from equity_backtest.domain.contracts import ActionType
from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.config import BacktestConfig
from equity_backtest.services.report import build_report
from equity_backtest.services.simulator import run_backtest
from equity_backtest.strategies import build_strategy
from helpers import (
    A,
    B,
    P,
    Scripted,
    action,
    bar,
    calendar,
    config,
    d,
    dataset,
    equity_by_day,
    fills_of,
    flat_bars,
    instrument,
    qty,
    run,
)

DELISTED_ON = d(4)  # the first day A no longer trades
SESSIONS = [d(1), d(2), d(3), d(4), d(5), d(8)]
BUY_BOTH = {d(1): {A: qty(100), B: qty(100)}}


def _dataset(terminal_value=80, with_action=True):
    """A trades at 100 until it is delisted; B trades at 50 throughout."""
    cal = calendar()
    bars = [*flat_bars(cal, A, SESSIONS[:3], 100), *flat_bars(cal, B, SESSIONS, 50)]
    actions = []
    if with_action:
        fields = {} if terminal_value is None else {"terminal_value_e4": P(terminal_value)}
        actions.append(
            action(cal, A, ActionType.DELISTING, DELISTED_ON, reason="test delisting", **fields)
        )
    return dataset(
        cal, [instrument(A, delisted_on=DELISTED_ON), instrument(B)], bars, actions=actions
    )


def test_the_instrument_stays_in_the_master_and_in_the_universe_while_it_traded():
    data = _dataset()
    strategy = Scripted({})
    run(data, strategy, config(d(1), d(8)))

    assert set(data.instruments) == {A, B}
    assert [item.instrument_id for item in data.delisted_instruments()] == [A]
    assert strategy.seen[d(3)]["tradable"] == (A, B)  # still tradable on its last day
    assert strategy.seen[d(4)]["tradable"] == (B,)
    # Its history does not vanish when it stops trading.
    assert strategy.sessions_seen(d(8), A) == [d(1), d(2), d(3)]


def test_a_holding_is_paid_out_at_the_terminal_value_and_every_step_is_on_the_record():
    result = run(_dataset(terminal_value=80), Scripted(BUY_BOTH), config(d(1), d(8)))
    equity = equity_by_day(result)

    assert equity[d(3)] == P(1_000_000)  # 985,000 cash + 10,000 in A + 5,000 in B
    assert equity[d(4)] == P(998_000)  # 100 shares of A paid out at 80, not 100
    assert result.final_positions == {B: 100}

    assert [dict(row) for row in result.delistings] == [
        {
            "action_id": f"CA-{A}-DELISTING-2024-01-04",
            "instrument_id": A,
            "session_date": "2024-01-04",
            "qty": 100,
            "terminal_value_e4": P(80),
            "last_mark_e4": P(100),
            "carried_value_e4": None,
            "resolution": "PAID_TERMINAL_VALUE",
            "proceeds_e4": P(8_000),
            "realized_pnl_e4": -P(2_000),
            "reason": "test delisting",
        }
    ]
    proceeds = [entry for entry in result.ledger if entry.kind.value == "DELISTING_PROCEEDS"]
    assert [(e.instrument_id, e.qty_delta, e.cash_delta_e4) for e in proceeds] == [
        (A, -100, P(8_000))
    ]
    assert result.metrics["realized_pnl_e4"] == -P(2_000)
    assert result.metrics["unresolved_delisted_value_e4"] == 0
    assert result.reconciliation["reconciled"] is True


def test_an_unknown_terminal_value_is_carried_and_flagged_not_dropped_or_assumed():
    cfg = config(d(1), d(8), delisting_unknown_value="freeze")
    result = run(_dataset(terminal_value=None), Scripted(BUY_BOTH), cfg)
    equity = equity_by_day(result)

    # Equity still contains the holding at its last mark...
    assert equity[d(4)] == equity[d(8)] == P(1_000_000)
    last = result.snapshots[-1]
    assert last.frozen_value_e4 == P(10_000)
    # ...and every report says how much of it is an assumption.
    assert result.metrics["unresolved_delisted_value_e4"] == P(10_000)
    assert result.metrics["final_equity_excluding_unresolved_e4"] == P(990_000)
    row = result.delistings[0]
    assert (row["resolution"], row["carried_value_e4"], row["proceeds_e4"]) == (
        "FROZEN_AT_LAST_MARK",
        P(10_000),
        None,
    )
    assert row["realized_pnl_e4"] is None  # unknown, not zero
    frozen = [entry for entry in result.ledger if entry.kind.value == "DELISTING_FROZEN"]
    assert [(e.qty_delta, e.cash_delta_e4) for e in frozen] == [(-100, 0)]
    caveats = {item["code"]: item["text"] for item in build_report(result)["caveats"]}
    assert "10,000.00" in caveats["UNRESOLVED_DELISTING"]
    assert result.reconciliation["pnl_identity_holds"] is True


def test_writing_off_an_unknown_terminal_value_is_a_recorded_choice():
    cfg = config(d(1), d(8), delisting_unknown_value="write_off")
    result = run(_dataset(terminal_value=None), Scripted(BUY_BOTH), cfg)
    equity = equity_by_day(result)

    assert equity[d(3)] == P(1_000_000)
    assert equity[d(4)] == P(990_000)
    row = result.delistings[0]
    assert (row["resolution"], row["proceeds_e4"], row["realized_pnl_e4"]) == (
        "WRITTEN_OFF",
        0,
        -P(10_000),
    )
    written_off = [entry for entry in result.ledger if entry.kind.value == "DELISTING_WRITE_OFF"]
    assert [(e.qty_delta, e.cash_delta_e4) for e in written_off] == [(-100, 0)]
    assert "DELISTING_WRITTEN_OFF" in {item["code"] for item in build_report(result)["caveats"]}
    assert result.manifest["config"]["delisting"] == {"unknown_terminal_value": "write_off"}


def test_a_terminal_value_of_zero_is_a_known_total_loss_not_an_unknown():
    result = run(_dataset(terminal_value=0), Scripted(BUY_BOTH), config(d(1), d(8)))

    row = result.delistings[0]
    assert (row["resolution"], row["proceeds_e4"], row["realized_pnl_e4"]) == (
        "PAID_TERMINAL_VALUE",
        0,
        -P(10_000),
    )
    assert result.metrics["unresolved_delisted_value_e4"] == 0


def test_a_delisting_with_no_holding_is_still_recorded():
    result = run(_dataset(), Scripted({}), config(d(1), d(8)))

    assert [(row["instrument_id"], row["resolution"]) for row in result.delistings] == [
        (A, "NO_POSITION")
    ]


def test_an_order_still_working_when_the_instrument_is_delisted_is_cancelled_with_a_reason():
    script = {d(3): {A: qty(100), B: qty(0)}}
    result = run(_dataset(), Scripted(script), config(d(1), d(8)))

    assert result.fills == ()
    state = result.orders[0]
    assert (state.order.instrument_id, state.status.value, state.reason) == (
        A,
        "CANCELLED",
        "DELISTED",
    )


def test_a_signal_for_a_delisted_instrument_is_rejected_on_the_record():
    script = {d(5): {A: qty(50), B: qty(10)}}
    result = run(_dataset(), Scripted(script), config(d(1), d(8)))

    assert fills_of(result) == [("2024-01-08", B, "BUY", 10, P(50))]
    assert [(row["instrument_id"], row["reason"]) for row in result.rejections] == [
        (A, "NOT_TRADABLE")
    ]
    assert len(result.signals) == 2  # the signal itself is kept


def test_a_delisted_instrument_with_no_delisting_record_is_refused():
    with pytest.raises(BacktestError) as caught:
        _dataset(with_action=False)

    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert [issue["code"] for issue in caught.value.details["issues"]] == ["DELISTING_UNRESOLVED"]


def test_a_bar_after_the_delisting_date_is_refused():
    cal = calendar()
    bars = [*flat_bars(cal, A, SESSIONS[:3], 100), bar(cal, A, d(5), 100)]
    gone = action(cal, A, ActionType.DELISTING, DELISTED_ON, terminal_value_e4=P(80))
    with pytest.raises(BacktestError) as caught:
        dataset(cal, [instrument(A, delisted_on=DELISTED_ON)], bars, actions=[gone])

    assert caught.value.details["issues"][0]["code"] == "BAR_OUTSIDE_LISTING"


def test_a_delisting_dated_differently_from_the_instrument_master_is_refused():
    cal = calendar()
    gone = action(cal, A, ActionType.DELISTING, d(5), terminal_value_e4=P(80))
    with pytest.raises(BacktestError) as caught:
        dataset(
            cal,
            [instrument(A, delisted_on=DELISTED_ON)],
            flat_bars(cal, A, SESSIONS[:3], 100),
            actions=[gone],
        )

    assert "DELISTING_DATE_MISMATCH" in [i["code"] for i in caught.value.details["issues"]]


def test_a_dataset_cut_off_before_the_delisting_does_not_know_about_it():
    earlier = _dataset().truncate_sessions(d(2))

    assert earlier.instruments[A].delisted_on is None
    assert earlier.corporate_actions == ()
    assert earlier.delisted_instruments() == ()


def test_the_synthetic_fixture_keeps_its_delisted_instrument_through_storage(
    synthetic, synthetic_dir
):
    loaded = load_dataset(synthetic_dir)
    delisted = [item.instrument_id for item in loaded.delisted_instruments()]

    assert delisted == ["FIX-EQ-0008"]
    assert len(loaded.instruments) == len(synthetic.instruments) == 8
    gone = loaded.instruments["FIX-EQ-0008"]
    bars = [item for item in loaded.bars if item.instrument_id == gone.instrument_id]
    assert len(bars) > 300  # its whole trading history is still there
    assert max(item.session_date for item in bars) < gone.delisted_on


def test_holding_the_synthetic_delisted_instrument_ends_in_a_recorded_payout(synthetic):
    cfg = BacktestConfig(
        start_date=date(2023, 1, 2),
        end_date=date(2024, 12, 31),
        initial_cash_e4=P(10_000_000),
        strategy_name="equal_weight_hold",
    )
    result = run_backtest(synthetic, build_strategy("equal_weight_hold"), cfg)

    bought = {fill.instrument_id for fill in result.fills}
    assert "FIX-EQ-0008" in bought  # the doomed instrument was not filtered out up front
    row = result.delistings[0]
    assert row["instrument_id"] == "FIX-EQ-0008"
    assert row["qty"] > 0
    assert row["resolution"] == "PAID_TERMINAL_VALUE"
    assert row["proceeds_e4"] == row["qty"] * row["terminal_value_e4"]
    assert row["terminal_value_e4"] < row["last_mark_e4"]  # the payout was below the last price
    assert "FIX-EQ-0008" not in result.final_positions
