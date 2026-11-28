"""Required scenario: fees and slippage reduce P&L appropriately.

"Appropriately" is taken literally: P&L falls by exactly the charges and the slippage
that the run reports, each worked out by hand below, and by nothing else.

The test fee schedule uses round rates that are easy to check: STT 10 bps on both sides,
exchange charge 0.3 bps, SEBI fee 0.01 bps, stamp duty 1.5 bps on buys only, no
brokerage, and 18% GST on brokerage + exchange charge + SEBI fee. Each component is
rounded half-up to the paisa. They are not real rates.
"""

from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

from equity_backtest.domain.contracts import Side
from equity_backtest.domain.execution import slipped_price
from equity_backtest.errors import BacktestError, ErrorCode
from equity_backtest.services.config import BacktestConfig, ExecutionSettings
from equity_backtest.services.report import build_report
from equity_backtest.services.simulator import run_backtest
from helpers import (
    A,
    B,
    P,
    Scripted,
    bar,
    calendar,
    config,
    d,
    dataset,
    fee_schedule,
    fills_of,
    flat_bars,
    instrument,
    qty,
    run,
)

ROUND_TRIP = {d(1): {A: qty(100)}, d(3): {A: qty(0)}}  # buy on the 2nd, sell on the 4th


def _flat(price=1000, schedules=None):
    cal = calendar()
    bars = flat_bars(cal, A, [d(1), d(2), d(3), d(4), d(5)], price)
    return dataset(cal, [instrument(A)], bars, schedules=schedules)


def _round_trip(**settings):
    return run(_flat(), Scripted(ROUND_TRIP), config(d(1), d(5), **settings))


def test_with_no_costs_and_no_slippage_a_flat_round_trip_makes_exactly_nothing():
    result = _round_trip()

    assert fills_of(result) == [
        ("2024-01-02", A, "BUY", 100, P(1000)),
        ("2024-01-04", A, "SELL", 100, P(1000)),
    ]
    assert result.metrics["net_pnl_e4"] == 0
    assert result.metrics["charges_e4"] == 0
    assert result.metrics["slippage_e4"] == 0


def test_charges_reduce_pnl_by_exactly_the_hand_computed_amount():
    result = _round_trip(cost_model="fee_schedule")
    buy, sell = (fill.charges for fill in result.fills)

    # Buy 100,000.00: STT 100.00, exchange 3.00, SEBI 0.10, stamp 15.00,
    # GST 18% of 3.10 = 0.558 -> 0.56.
    assert (buy.stt_e4, buy.exchange_txn_e4, buy.sebi_e4, buy.stamp_duty_e4, buy.gst_e4) == (
        P(100),
        P(3),
        P("0.10"),
        P(15),
        P("0.56"),
    )
    assert buy.total_e4 == P("118.66")
    # Sell 100,000.00: the same without stamp duty.
    assert sell.stamp_duty_e4 == 0
    assert sell.total_e4 == P("103.66")

    assert result.metrics["charges_e4"] == P("222.32")
    assert result.metrics["net_pnl_e4"] == -P("222.32")
    assert result.metrics["charges_by_component_e4"] == {
        "brokerage": 0,
        "stt": P(200),
        "exchange_txn": P(6),
        "sebi": P("0.20"),
        "stamp_duty": P(15),
        "gst": P("1.12"),
    }
    assert {fill.charges.schedule_id for fill in result.fills} == {"TEST-NSE-DELIVERY"}


def test_slippage_reduces_pnl_by_exactly_the_price_moved_against_each_fill():
    result = _round_trip(slippage_bps="10")

    # 10 bps of 1000 is 1.00: buy at 1001, sell at 999, on 100 shares each.
    assert [fill.price_e4 for fill in result.fills] == [P(1001), P(999)]
    assert [fill.reference_price_e4 for fill in result.fills] == [P(1000), P(1000)]
    assert [fill.slippage_e4 for fill in result.fills] == [P(100), P(100)]
    assert result.metrics["slippage_e4"] == P(200)
    assert result.metrics["net_pnl_e4"] == -P(200)


def test_charges_and_slippage_together_add_up_and_charges_follow_the_slipped_price():
    result = _round_trip(cost_model="fee_schedule", slippage_bps="10")
    buy, sell = (fill.charges for fill in result.fills)

    # Buy 100,100.00: STT 100.10, exchange 3.003 -> 3.00, SEBI 0.1001 -> 0.10,
    # stamp 15.015 -> 15.02 (half-up), GST 0.56.
    assert buy.total_e4 == P("118.78")
    # Sell 99,900.00: STT 99.90, exchange 2.997 -> 3.00, SEBI 0.0999 -> 0.10, GST 0.56.
    assert sell.total_e4 == P("103.56")
    assert result.metrics["net_pnl_e4"] == -(P(200) + P("222.34"))
    assert result.reconciliation["pnl_identity_holds"] is True


@pytest.mark.parametrize("policy", ["next_open", "next_close", "next_ohlc4"])
def test_each_friction_only_ever_makes_the_result_worse(policy):
    def pnl(**settings):
        return _round_trip(fill_policy=policy, **settings).metrics["net_pnl_e4"]

    free = pnl()
    with_fees = pnl(cost_model="fee_schedule")
    with_slippage = pnl(slippage_bps="5")
    with_more_slippage = pnl(slippage_bps="25")
    with_both = pnl(cost_model="fee_schedule", slippage_bps="25")

    assert free == 0
    assert with_fees < free
    assert with_more_slippage < with_slippage < free
    assert with_both < with_fees
    assert with_both < with_more_slippage


def test_slippage_is_rounded_to_the_tick_against_the_trader():
    tick = P("0.05")
    one_bp = Fraction(1, 10_000)

    # 1 bp of 250.00 is 0.025, which is not on the 0.05 grid.
    assert slipped_price(P(250), Side.BUY, one_bp, tick) == P("250.05")
    assert slipped_price(P(250), Side.SELL, one_bp, tick) == P("249.95")
    # A reference that is already off the grid is also moved the costly way.
    assert slipped_price(P("100.03"), Side.BUY, Fraction(0), tick) == P("100.05")
    assert slipped_price(P("100.03"), Side.SELL, Fraction(0), tick) == P("100.00")


def test_seeded_jitter_adds_only_adverse_slippage_within_its_bound():
    cal = calendar()
    sessions = cal.sessions(d(1), d(31))
    data = dataset(cal, [instrument(A)], flat_bars(cal, A, sessions, 1000))
    # Alternate between 100 and 0 shares so that there is a fill on most sessions.
    script = {day: {A: qty(100 if index % 2 == 0 else 0)} for index, day in enumerate(sessions)}
    cfg = config(d(1), d(31), slippage_bps="10", slippage_jitter_bps="5")
    result = run(data, Scripted(script), cfg)

    assert len(result.fills) >= 20
    for fill in result.fills:
        gap = fill.price_e4 - fill.reference_price_e4
        adverse = gap if fill.side is Side.BUY else -gap
        assert P(1) <= adverse <= P("1.50")  # between 10 and 15 bps of 1000
    assert len({fill.price_e4 for fill in result.fills}) > 4  # the jitter really varies


def test_a_buy_that_cash_cannot_cover_including_charges_is_cut_down_not_overdrawn():
    data = _flat()
    cfg = config(d(1), d(5), cash=100_000, cost_model="fee_schedule")
    result = run(data, Scripted({d(1): {A: qty(100)}}), cfg)

    # 100 shares cost 100,000.00 plus 118.66 in charges. 99 shares cost 99,000.00 plus
    # 117.47, which fits.
    assert fills_of(result) == [("2024-01-02", A, "BUY", 99, P(1000))]
    state = result.orders[0]
    assert (state.status.value, state.reason, state.filled_qty) == (
        "CANCELLED",
        "INSUFFICIENT_CASH",
        99,
    )
    assert min(snapshot.cash_e4 for snapshot in result.snapshots) == P(100_000) - P(99_000) - P(
        "117.47"
    )
    assert result.diagnostics["orders_limited_by_cash"] == 1


def test_a_fill_on_a_date_no_fee_schedule_covers_stops_the_run_instead_of_charging_zero():
    expired = fee_schedule(effective_to=d(2))
    with pytest.raises(BacktestError) as caught:
        run(
            _flat(schedules=[expired]),
            Scripted(ROUND_TRIP),
            config(d(1), d(5), cost_model="fee_schedule"),
        )

    assert caught.value.code is ErrorCode.STALE_INPUT
    assert caught.value.details["date"] == "2024-01-04"


def test_a_dataset_with_no_fee_schedules_cannot_be_run_with_costs_switched_on():
    with pytest.raises(BacktestError) as caught:
        run(
            _flat(schedules=[]), Scripted(ROUND_TRIP), config(d(1), d(5), cost_model="fee_schedule")
        )
    assert caught.value.code is ErrorCode.STALE_INPUT


def test_the_schedule_in_force_on_the_fill_date_is_the_one_charged():
    first = fee_schedule("TEST-OLD", effective_to=d(2), stt_bps="10")
    second = fee_schedule("TEST-NEW", effective_from=d(3), stt_bps="20")
    result = run(
        _flat(schedules=[first, second]),
        Scripted(ROUND_TRIP),
        config(d(1), d(5), cost_model="fee_schedule"),
    )

    assert [fill.charges.schedule_id for fill in result.fills] == ["TEST-OLD", "TEST-NEW"]
    assert [fill.charges.stt_e4 for fill in result.fills] == [P(100), P(200)]
    assert result.manifest["cost_model"]["schedules_used"] == ["TEST-NEW", "TEST-OLD"]


def test_the_report_says_when_costs_or_slippage_were_switched_off_or_unverified():
    def codes(**settings):
        return {item["code"] for item in build_report(_round_trip(**settings))["caveats"]}

    assert {"COSTS_DISABLED", "NO_SLIPPAGE", "UNLIMITED_LIQUIDITY"} <= codes()
    with_costs = codes(cost_model="fee_schedule", slippage_bps="5", max_participation_rate="0.1")
    assert "FEE_RATES_UNVERIFIED" in with_costs
    assert not {"COSTS_DISABLED", "NO_SLIPPAGE", "UNLIMITED_LIQUIDITY"} & with_costs


def test_on_the_synthetic_dataset_equity_falls_by_exactly_the_reported_frictions(synthetic):
    """The same share-count trades under four settings, so only the frictions differ."""
    sessions = synthetic.calendar.sessions(date(2023, 2, 1), date(2023, 12, 29))
    names = [item.instrument_id for item in synthetic.listed_on(sessions[0])][:4]
    script = {
        day: {
            iid: qty(200 + 50 * ((index // 15 + position) % 3))
            for position, iid in enumerate(names)
        }
        for index, day in enumerate(sessions)
        if index % 15 == 0
    }

    def result_for(cost_model, slippage):
        cfg = BacktestConfig(
            start_date=sessions[0],
            end_date=sessions[-1],
            initial_cash_e4=P(50_000_000),
            strategy_name="scripted",
            cost_model=cost_model,
            execution=ExecutionSettings(slippage_bps=slippage),
        )
        return run_backtest(synthetic, Scripted(script, watch=()), cfg)

    free = result_for("zero", "0")
    fees = result_for("fee_schedule", "0")
    slip = result_for("zero", "7")
    both = result_for("fee_schedule", "7")

    def trades(result):
        return [(f.session_date, f.instrument_id, f.side, f.qty) for f in result.fills]

    assert len(free.fills) > 40
    assert trades(free) == trades(fees) == trades(slip) == trades(both)

    def final(result):
        return result.metrics["final_equity_e4"]

    assert fees.metrics["charges_e4"] > 0
    assert slip.metrics["slippage_e4"] > 0
    assert final(free) - final(fees) == fees.metrics["charges_e4"]
    assert final(free) - final(slip) == slip.metrics["slippage_e4"]
    assert final(free) - final(both) == both.metrics["charges_e4"] + both.metrics["slippage_e4"]
    assert final(both) < min(final(fees), final(slip)) < final(free)


def test_a_volume_cap_spreads_an_order_over_sessions_and_reports_it():
    cal = calendar()
    bars = [bar(cal, B, day, 100, volume=1_000) for day in [d(1), d(2), d(3), d(4), d(5)]]
    data = dataset(cal, [instrument(B)], bars)
    cfg = config(d(1), d(5), max_participation_rate="0.1", order_ttl_sessions=2)
    result = run(data, Scripted({d(1): {B: qty(250)}}), cfg)

    # 10% of 1,000 shares is 100 a session; the order lives for two sessions.
    assert fills_of(result) == [
        ("2024-01-02", B, "BUY", 100, P(100)),
        ("2024-01-03", B, "BUY", 100, P(100)),
    ]
    state = result.orders[0]
    assert (state.status.value, state.reason, state.filled_qty) == ("CANCELLED", "EXPIRED", 200)
    assert result.diagnostics["order_sessions_limited_by_volume"] == 2
    assert "VOLUME_LIMITED" in {item["code"] for item in build_report(result)["caveats"]}
