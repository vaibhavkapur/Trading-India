from __future__ import annotations

from datetime import date, time
from fractions import Fraction

import pytest

from equity_backtest.domain.calendar import TradingCalendar
from equity_backtest.domain.contracts import Side
from equity_backtest.domain.costs import (
    FeeSchedule,
    FeeScheduleBook,
    RateComponent,
    ScheduleCostModel,
    ZeroCostModel,
)
from equity_backtest.domain.execution import affordable_qty, volume_budget
from equity_backtest.errors import BacktestError, ErrorCode
from helpers import BOTH, P, calendar, d, fee_schedule, instrument

# -- calendar -----------------------------------------------------------------------


def test_sessions_are_weekdays_that_are_not_holidays():
    cal = calendar(holidays={d(26): "Republic Day"})

    january = cal.sessions(d(1), d(31))
    assert len(january) == 22  # 23 weekdays, one holiday
    assert d(26) not in january
    assert all(day.weekday() < 5 for day in january)
    assert cal.previous_session(d(29)) == d(25)
    assert cal.previous_session(d(1)) is None


def test_a_special_session_opens_a_day_that_would_otherwise_be_closed():
    cal = TradingCalendar(
        calendar_id="TEST",
        version="v1",
        exchange="NSE",
        source="test",
        valid_from=d(1),
        valid_to=d(31),
        holidays={},
        special_sessions={d(20): "Special Saturday session"},
    )
    assert cal.is_session(d(20)) is True
    assert cal.is_session(d(21)) is False

    with pytest.raises(BacktestError):  # an ordinary weekday cannot be a "special" session
        TradingCalendar(
            calendar_id="TEST",
            version="v1",
            exchange="NSE",
            source="test",
            valid_from=d(1),
            valid_to=d(31),
            holidays={},
            special_sessions={d(2): "no"},
        )


def test_the_session_window_is_in_indian_time_and_stored_in_utc():
    cal = calendar()
    assert (cal.open_time, cal.close_time) == (time(9, 15), time(15, 30))
    assert cal.open_utc(d(2)).isoformat() == "2024-01-02T03:45:00+00:00"
    assert cal.close_utc(d(2)).isoformat() == "2024-01-02T10:00:00+00:00"


@pytest.mark.parametrize("day", [date(2023, 12, 29), date(2025, 1, 1)])
def test_every_query_outside_the_valid_range_is_stale_input(day):
    cal = calendar()
    for query in (
        lambda: cal.is_session(day),
        lambda: cal.sessions(day, day),
        lambda: cal.previous_session(day),
        lambda: cal.sessions_between(day, d(5)),
    ):
        with pytest.raises(BacktestError) as caught:
            query()
        assert caught.value.code is ErrorCode.STALE_INPUT


def test_offset_refuses_a_day_that_is_not_a_session_and_stops_at_the_calendars_end():
    cal = calendar(start=d(1), end=d(31))
    with pytest.raises(BacktestError) as caught:
        cal.offset(d(6), 1)
    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert cal.offset(d(31), 1) is None
    assert cal.offset(d(31), 0) == d(31)


def test_a_calendar_survives_serialisation_and_checks_its_schema_version():
    cal = calendar(holidays={d(26): "Republic Day"})
    data = cal.to_dict()

    assert TradingCalendar.from_dict(data) == cal
    assert data["timezone"] == "Asia/Kolkata"
    with pytest.raises(BacktestError) as caught:
        TradingCalendar.from_dict({**data, "schema_version": "9.0.0"})
    assert caught.value.code is ErrorCode.SCHEMA_VERSION_MISMATCH
    with pytest.raises(BacktestError):
        TradingCalendar.from_dict({**data, "timezone": "America/New_York"})


# -- costs --------------------------------------------------------------------------


def test_each_component_is_rounded_on_its_own_and_gst_applies_to_its_base_only():
    charges = fee_schedule().charges(Side.BUY, P("12345.67"))

    # 12,345.67: STT 10 bps = 12.34567 -> 12.35; exchange 0.3 bps = 0.3703701 -> 0.37;
    # SEBI 0.01 bps = 0.012345... -> 0.01; stamp 1.5 bps = 1.8518505 -> 1.85;
    # GST 18% of (0.37 + 0.01) = 0.0684 -> 0.07.
    assert charges.stt_e4 == P("12.35")
    assert charges.exchange_txn_e4 == P("0.37")
    assert charges.sebi_e4 == P("0.01")
    assert charges.stamp_duty_e4 == P("1.85")
    assert charges.gst_e4 == P("0.07")
    assert charges.brokerage_e4 == 0
    assert charges.total_e4 == P("14.65")


def test_a_component_is_charged_only_on_its_sides_and_respects_its_cap():
    capped = RateComponent("brokerage", Fraction(3, 10_000), BOTH, cap_e4=P(20))
    assert capped.raw_amount(Side.BUY, P(10_000)) == P(3)
    assert capped.raw_amount(Side.BUY, P(1_000_000)) == P(20)  # 300.00 capped at 20.00

    buy_only = RateComponent("stamp_duty", Fraction(15, 1_000_000), frozenset({Side.BUY}))
    assert buy_only.raw_amount(Side.SELL, P(1_000_000)) == 0


def test_charges_never_fall_as_the_trade_grows():
    schedule = fee_schedule(brokerage_bps="3")
    previous = 0
    for notional in range(0, P(5_000), P(37)):
        total = schedule.charges(Side.BUY, notional).total_e4
        assert total >= previous
        previous = total


def test_a_schedule_survives_serialisation_exactly():
    schedule = fee_schedule(stt_bps="10", exchange_bps="0.297", verified=False)
    data = schedule.to_dict()

    assert FeeSchedule.from_dict(data) == schedule
    assert data["components"]["exchange_txn"]["rate_bps"] == "0.297"
    assert data["components"]["stamp_duty"]["sides"] == ["BUY"]
    assert data["verified"] is False


def test_a_schedule_must_say_whether_it_is_verified_and_define_every_component():
    data = fee_schedule().to_dict()
    for broken in (
        {key: value for key, value in data.items() if key != "verified"},
        {**data, "verified": "yes"},
        {**data, "components": {"stt": data["components"]["stt"]}},
        {**data, "rounding": {"quantum": "0.01", "mode": "bankers"}},
    ):
        with pytest.raises(BacktestError) as caught:
            FeeSchedule.from_dict(broken)
        assert caught.value.code is ErrorCode.INVALID_INPUT


def test_the_book_selects_by_exchange_and_date_and_refuses_gaps_and_overlaps():
    old = fee_schedule("OLD", effective_to=d(31))
    new = fee_schedule("NEW", effective_from=d(1, 3))
    bse = fee_schedule("BSE", exchange="BSE")
    book = FeeScheduleBook([new, bse, old])

    assert book.select("NSE", "EQ", "DELIVERY", d(31)).schedule_id == "OLD"
    assert book.select("NSE", "EQ", "DELIVERY", d(1, 3)).schedule_id == "NEW"
    assert book.select("BSE", "EQ", "DELIVERY", d(15, 2)).schedule_id == "BSE"
    for arguments in (("NSE", "EQ", "DELIVERY", d(15, 2)), ("NSE", "EQ", "INTRADAY", d(5))):
        with pytest.raises(BacktestError) as caught:
            book.select(*arguments)
        assert caught.value.code is ErrorCode.STALE_INPUT

    with pytest.raises(BacktestError):
        FeeScheduleBook([fee_schedule("ONE"), fee_schedule("TWO", effective_from=d(1, 6))])
    with pytest.raises(BacktestError):
        FeeScheduleBook([fee_schedule("SAME"), fee_schedule("SAME", exchange="BSE")])


def test_the_cost_models_describe_themselves_and_record_what_they_used():
    model = ScheduleCostModel(FeeScheduleBook([fee_schedule()]))
    model.charges(instrument(), Side.BUY, P(1_000), d(2))

    assert model.describe() == {"model": "fee_schedule", "product": "DELIVERY"}
    assert sorted(model.used) == ["TEST-NSE-DELIVERY"]
    assert ZeroCostModel().charges(instrument(), Side.BUY, P(1_000), d(2)).total_e4 == 0
    assert ZeroCostModel().describe() == {"model": "zero"}


# -- execution rules ----------------------------------------------------------------


def test_the_volume_budget_rounds_down_and_none_means_no_cap():
    assert volume_budget(1_999, Fraction(1, 10)) == 199
    assert volume_budget(9, Fraction(1, 10)) == 0
    assert volume_budget(0, Fraction(1, 2)) == 0
    assert volume_budget(1_000, None) is None


def test_affordable_quantity_is_the_largest_that_fits_charges_included():
    schedule = fee_schedule()

    def charges(notional: int) -> int:
        return schedule.charges(Side.BUY, notional).total_e4

    price = P(1000)
    for cash, wanted, lot in [
        (P(100_000), 100, 1),
        (P(100_118), 100, 1),
        (P(100_119), 100, 1),
        (P(50_500), 100, 10),
        (P(999), 5, 1),
        (P(1_000_000), 7, 1),
    ]:
        got = affordable_qty(cash, price, wanted, lot, charges)
        assert got % lot == 0 and 0 <= got <= wanted
        assert got * price + charges(got * price) <= cash or got == 0
        if got < wanted - wanted % lot:
            more = got + lot
            assert more * price + charges(more * price) > cash
    assert affordable_qty(P(100_118), price, 100, 1, charges) == 99
    assert affordable_qty(P(100_119), price, 100, 1, charges) == 100
