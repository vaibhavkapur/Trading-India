from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from equity_backtest.domain.money import (
    bps,
    div_half_even,
    fmt_e4,
    fmt_inr,
    parse_fraction,
    round_fraction,
    round_to_tick,
    to_e4,
)
from equity_backtest.domain.timeutil import (
    fmt_ts,
    from_epoch_us,
    ist_to_utc,
    parse_date,
    parse_ts,
    to_epoch_us,
)
from equity_backtest.errors import BacktestError, ErrorCode


@pytest.mark.parametrize(
    ("value", "units"),
    [
        ("12.3456", 123_456),
        ("100", 1_000_000),
        (7, 70_000),
        (Decimal("0.05"), 500),
        ("-1.5", -15_000),
    ],
)
def test_amounts_convert_to_integer_units_exactly(value, units):
    assert to_e4(value) == units


@pytest.mark.parametrize("value", [1.5, True, "12.34567", "abc", "nan", "inf", None])
def test_amounts_that_cannot_be_exact_are_refused(value):
    with pytest.raises(BacktestError) as caught:
        to_e4(value, "price")
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_formatting_is_exact_and_handles_negatives():
    assert fmt_e4(123_456) == "12.3456"
    assert fmt_e4(-5) == "-0.0005"
    assert fmt_e4(0) == "0.0000"
    assert to_e4(fmt_e4(987_654_321)) == 987_654_321
    assert fmt_inr(123_456_789) == "12,345.68"
    assert fmt_inr(-123_450_000) == "-12,345.00"
    assert fmt_inr(50) == "0.01"  # half a paisa rounds up for display


@pytest.mark.parametrize(
    ("value", "mode", "expected"),
    [
        (Fraction(5, 2), "half_up", 3),
        (Fraction(5, 2), "half_even", 2),
        (Fraction(7, 2), "half_even", 4),
        (Fraction(5, 2), "ceil", 3),
        (Fraction(5, 2), "floor", 2),
        (Fraction(9, 4), "half_up", 2),
        (Fraction(11, 4), "half_even", 3),
        (Fraction(2), "ceil", 2),
    ],
)
def test_each_rounding_mode(value, mode, expected):
    assert round_fraction(value, 1, mode) == expected


def test_rounding_to_a_quantum_and_bad_arguments():
    assert round_fraction(Fraction(1549), 100, "half_up") == 1500
    assert round_fraction(Fraction(1550), 100, "half_up") == 1600
    assert div_half_even(5, 2) == 2
    assert div_half_even(7, 2) == 4
    with pytest.raises(BacktestError):
        round_fraction(Fraction(1), 0, "half_up")
    with pytest.raises(BacktestError):
        round_fraction(Fraction(1, 3), 1, "nearest")


def test_tick_rounding_has_a_direction_and_never_reaches_zero():
    assert round_to_tick(1_000_300, 500, up=True) == 1_000_500
    assert round_to_tick(1_000_300, 500, up=False) == 1_000_000
    assert round_to_tick(1_000_500, 500, up=True) == 1_000_500
    assert round_to_tick(100, 500, up=False) == 500


def test_rates_are_exact_fractions():
    assert bps("10") == Fraction(1, 1000)
    assert bps("0.297") == Fraction(297, 10_000_000)
    assert parse_fraction("0.1") + parse_fraction("0.2") == parse_fraction("0.3")
    with pytest.raises(BacktestError):
        parse_fraction(0.1)


def test_timestamps_must_carry_an_offset_and_are_held_in_utc():
    parsed = parse_ts("2024-01-02T15:30:00+05:30")
    assert parsed == datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)
    assert parse_ts("2024-01-02T10:00:00Z") == parsed
    assert fmt_ts(parsed) == "2024-01-02T10:00:00Z"
    assert fmt_ts(parsed + timedelta(microseconds=5)) == "2024-01-02T10:00:00.000005Z"
    for bad in ("2024-01-02T10:00:00", "yesterday", 5):
        with pytest.raises(BacktestError):
            parse_ts(bad)


def test_indian_session_times_convert_to_utc_with_a_fixed_offset():
    assert ist_to_utc(date(2024, 1, 2), time(9, 15)) == datetime(
        2024, 1, 2, 3, 45, tzinfo=timezone.utc
    )
    # Midnight in India is still the previous day in UTC.
    assert ist_to_utc(date(2024, 1, 2), time(0, 0)).date() == date(2024, 1, 1)


def test_epoch_microseconds_round_trip():
    moment = datetime(2024, 5, 24, 10, 0, 0, 123_456, tzinfo=timezone.utc)
    assert from_epoch_us(to_epoch_us(moment)) == moment
    assert to_epoch_us(datetime(1970, 1, 1, tzinfo=timezone.utc)) == 0


def test_dates_are_not_timestamps():
    assert parse_date("2024-02-29") == date(2024, 2, 29)
    for bad in ("2023-02-29", "29/02/2024", datetime(2024, 1, 1), 20240101):
        with pytest.raises(BacktestError):
            parse_date(bad)
