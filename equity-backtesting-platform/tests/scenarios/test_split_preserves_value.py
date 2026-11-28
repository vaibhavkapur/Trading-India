"""Required scenario: a split preserves economic value.

A split or bonus changes how many shares there are and what each is worth, and nothing
else: not equity, not cost basis, not P&L, and not what a strategy concludes from prices.
"""

from __future__ import annotations

from datetime import timedelta

from equity_backtest.domain.contracts import ActionType
from equity_backtest.services.report import build_report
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
    equity_by_day,
    fills_of,
    flat_bars,
    instrument,
    qty,
    run,
)


def _split_dataset(num=5, den=1, before=1000, after=200, last=210, **action_fields):
    """Flat at ``before`` for three sessions, then ``num``:``den`` on January 4th."""
    cal = calendar()
    bars = [
        *flat_bars(cal, A, [d(1), d(2), d(3)], before, volume=1_000_000),
        bar(cal, A, d(4), after, volume=5_000_000),
        bar(cal, A, d(5), after, volume=5_000_000),
        bar(cal, A, d(8), after, last, volume=5_000_000),
    ]
    split = action(cal, A, ActionType.SPLIT, d(4), ratio_num=num, ratio_den=den, **action_fields)
    return dataset(cal, [instrument(A)], bars, actions=[split])


def test_equity_is_unchanged_across_a_five_for_one_split():
    result = run(_split_dataset(), Scripted({d(1): {A: qty(100)}}), config(d(1), d(8)))
    equity = equity_by_day(result)

    assert fills_of(result) == [("2024-01-02", A, "BUY", 100, P(1000))]
    assert equity[d(3)] == P(1_000_000)  # 900,000 cash + 100 shares at 1000
    assert equity[d(4)] == P(1_000_000)  # 900,000 cash + 500 shares at 200
    assert result.final_positions == {A: 500}
    assert equity[d(8)] == P(1_005_000)  # 500 shares at 210

    assert result.metrics["realized_pnl_e4"] == 0
    assert result.metrics["unrealized_pnl_e4"] == P(5_000)
    assert result.metrics["net_pnl_e4"] == P(5_000)


def test_the_split_is_one_ledger_entry_that_moves_shares_and_no_cash():
    result = run(_split_dataset(), Scripted({d(1): {A: qty(100)}}), config(d(1), d(8)))

    entries = [entry for entry in result.ledger if entry.kind.value == "SPLIT"]
    assert [(e.session_date, e.qty_delta, e.cash_delta_e4, e.note) for e in entries] == [
        (d(4), 400, 0, "5:1")
    ]
    assert entries[0].ts < calendar().open_utc(d(4))  # before the ex-date opens
    assert [
        (row["action_type"], row["qty_before"], row["qty_after"], row["ratio"], row["cash_e4"])
        for row in result.corporate_actions
    ] == [("SPLIT", 100, 500, "5:1", 0)]
    assert result.reconciliation["reconciled"] is True


def test_the_strategys_price_history_is_restated_from_the_ex_date_and_not_before():
    strategy = Scripted({})
    run(_split_dataset(), strategy, config(d(1), d(8)))

    # The day before: the split is announced but has not happened. Nothing is restated.
    assert strategy.closes(d(3), A) == [P(1000)] * 3
    # From the ex-date the earlier closes are divided by five, so the series is continuous.
    assert strategy.closes(d(4), A) == [P(200)] * 4
    assert strategy.closes(d(4), A, raw=True) == [P(1000)] * 3 + [P(200)]
    volumes = [item.volume for item in strategy.seen[d(4)]["history"][A]]
    assert volumes == [5_000_000] * 4


def test_a_weight_target_does_not_trade_just_because_of_a_split():
    half = {A: "0.5"}
    result = run(_split_dataset(last=200), Scripted({d(1): half, d(4): half}), config(d(1), d(8)))

    # 500 shares at 1000 before, 2,500 at 200 after: the same half of equity both times.
    assert fills_of(result) == [("2024-01-02", A, "BUY", 500, P(1000))]
    assert len(result.orders) == 1
    assert result.final_positions == {A: 2500}


def test_a_fractional_entitlement_is_paid_in_cash_and_value_is_still_preserved():
    # 3-for-2 on 101 shares: 151 whole shares and half a share, paid out at 400 a share.
    data = _split_dataset(num=3, den=2, before=600, after=400, last=400)
    result = run(data, Scripted({d(1): {A: qty(101)}}), config(d(1), d(8)))
    equity = equity_by_day(result)

    assert result.final_positions == {A: 151}
    in_lieu = [entry for entry in result.ledger if entry.kind.value == "CASH_IN_LIEU"]
    assert [entry.cash_delta_e4 for entry in in_lieu] == [P(200)]
    assert equity[d(3)] == equity[d(4)] == P(1_000_000)
    assert result.metrics["realized_pnl_e4"] == 0  # the half share left at its own cost
    assert result.metrics["unrealized_pnl_e4"] == 0


def test_a_bonus_issue_behaves_like_a_split():
    cal = calendar()
    bars = [*flat_bars(cal, A, [d(1), d(2), d(3)], 500), *flat_bars(cal, A, [d(4), d(5)], 250)]
    bonus = action(cal, A, ActionType.BONUS, d(4), ratio_num=2, ratio_den=1)
    data = dataset(cal, [instrument(A)], bars, actions=[bonus])
    result = run(data, Scripted({d(1): {A: qty(40)}}), config(d(1), d(5)))
    equity = equity_by_day(result)

    assert result.final_positions == {A: 80}
    assert equity[d(3)] == equity[d(4)] == P(1_000_000)


def test_a_reverse_split_preserves_value_too():
    data = _split_dataset(num=1, den=10, before=20, after=200, last=200)
    result = run(data, Scripted({d(1): {A: qty(1000)}}), config(d(1), d(8)))
    equity = equity_by_day(result)

    assert result.final_positions == {A: 100}
    assert equity[d(3)] == equity[d(4)] == P(1_000_000)


def test_an_order_sized_before_the_split_is_cancelled_rather_than_filled_at_the_new_price():
    # Decided on the 3rd for 100 old shares; the 4th is the ex-date.
    result = run(_split_dataset(), Scripted({d(3): {A: qty(100)}}), config(d(1), d(8)))

    assert result.fills == ()
    state = result.orders[0]
    assert (state.status.value, state.reason, state.closed_session) == (
        "CANCELLED",
        "CORPORATE_ACTION",
        d(4),
    )


def test_a_split_with_no_position_changes_nothing():
    result = run(_split_dataset(), Scripted({}), config(d(1), d(8)))

    assert [entry.kind.value for entry in result.ledger] == ["DEPOSIT"]
    assert set(equity_by_day(result).values()) == {P(1_000_000)}
    assert result.corporate_actions[0]["qty_before"] == 0
    assert result.corporate_actions[0]["qty_after"] == 0


def test_a_split_published_late_still_adjusts_holdings_on_time_and_is_reported():
    cal = calendar()
    late = cal.open_utc(d(5)) - timedelta(minutes=45)  # the morning after the ex-date
    strategy = Scripted({d(1): {A: qty(100)}})
    result = run(_split_dataset(available_at=late), strategy, config(d(1), d(8)))
    equity = equity_by_day(result)

    # The venue split the shares on the ex-date whether or not anyone was told.
    assert strategy.seen[d(4)]["positions"] == {A: 500}
    assert equity[d(3)] == equity[d(4)] == P(1_000_000)
    # The strategy's history shows the unexplained drop until the action is published.
    assert strategy.closes(d(4), A) == [P(1000)] * 3 + [P(200)]
    assert strategy.closes(d(5), A) == [P(200)] * 5
    assert result.diagnostics["actions_published_after_effect"] == 1
    codes = [item["code"] for item in build_report(result)["caveats"]]
    assert "LATE_CORPORATE_ACTIONS" in codes
