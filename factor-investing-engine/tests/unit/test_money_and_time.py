from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from factor_engine.domain.money import (
    PPM,
    apply_rate_half_up,
    fraction_to_ppm,
    inr_to_paise,
    paise_to_inr,
    stable_id,
    to_decimal,
)
from factor_engine.domain.timeutil import (
    IST,
    UTC,
    decision_time_utc,
    iso_utc,
    parse_hhmm,
    to_aware_utc,
    to_naive_utc,
)
from factor_engine.errors import EXIT_CODES, EngineError, ErrorCode


def test_inr_to_paise_is_exact() -> None:
    assert inr_to_paise("100000000") == 10_000_000_000
    assert inr_to_paise("0.05") == 5
    assert inr_to_paise(Decimal("1234.56")) == 123_456
    assert inr_to_paise(7) == 700


@pytest.mark.parametrize("bad", ["0.001", "abc", "NaN", "Infinity"])
def test_inr_to_paise_rejects_inexact_or_non_numeric(bad: str) -> None:
    with pytest.raises(EngineError) as excinfo:
        inr_to_paise(bad)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_binary_floats_are_refused_for_exact_quantities() -> None:
    with pytest.raises(EngineError) as excinfo:
        to_decimal(0.1)  # type: ignore[arg-type]
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_paise_to_inr_round_trips_and_keeps_sign() -> None:
    assert paise_to_inr(123_405) == "1234.05"
    assert paise_to_inr(-5) == "-0.05"
    assert paise_to_inr(0) == "0.00"
    for paise in (1, 99, 100, 681_800_788):
        assert inr_to_paise(paise_to_inr(paise)) == paise


def test_fraction_to_ppm() -> None:
    assert fraction_to_ppm("0.08") == 80_000
    assert fraction_to_ppm("1") == PPM
    assert fraction_to_ppm("0") == 0
    for bad in ("1.5", "-0.1", "0.0000001"):
        with pytest.raises(EngineError):
            fraction_to_ppm(bad)


def test_apply_rate_rounds_half_up_to_a_paisa() -> None:
    assert apply_rate_half_up(1_000, Decimal("0.0005")) == 1  # 0.5 -> 1
    assert apply_rate_half_up(1_000, Decimal("0.0004")) == 0  # 0.4 -> 0
    assert apply_rate_half_up(5_000, Decimal("0.0005")) == 3  # 2.5 -> 3; half-even would give 2
    assert apply_rate_half_up(0, Decimal("0.5")) == 0


def test_stable_id_is_deterministic_and_input_sensitive() -> None:
    first = stable_id("obs", "dataset", "earnings_yield", date(2021, 6, 30))
    assert first == stable_id("obs", "dataset", "earnings_yield", date(2021, 6, 30))
    assert first != stable_id("obs", "dataset", "earnings_yield", date(2021, 7, 30))
    assert first.startswith("obs_") and len(first) == len("obs_") + 16


def test_decision_time_converts_ist_to_utc() -> None:
    decided = decision_time_utc(date(2021, 6, 30), time(15, 30))
    assert decided == datetime(2021, 6, 30, 10, 0, tzinfo=UTC)
    assert IST.utcoffset(None) == timedelta(hours=5, minutes=30)
    # Early-morning IST falls on the previous UTC date.
    assert decision_time_utc(date(2021, 7, 1), time(2, 0)) == datetime(
        2021, 6, 30, 20, 30, tzinfo=UTC
    )


def test_naive_and_aware_conversions() -> None:
    aware = datetime(2021, 6, 30, 15, 30, tzinfo=IST)
    naive = to_naive_utc(aware)
    assert naive == datetime(2021, 6, 30, 10, 0) and naive.tzinfo is None
    assert to_aware_utc(naive) == aware
    assert iso_utc(naive) == "2021-06-30T10:00:00Z"
    assert to_aware_utc(aware).tzinfo == timezone.utc
    with pytest.raises(EngineError) as excinfo:
        to_naive_utc(datetime(2021, 6, 30, 10, 0))
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_parse_hhmm() -> None:
    assert parse_hhmm("09:15") == time(9, 15)
    for bad in ("25:00", "1530", "", "ab:cd"):
        with pytest.raises(EngineError) as excinfo:
            parse_hhmm(bad)
        assert excinfo.value.code is ErrorCode.CONFIG_INVALID


def test_every_error_code_has_a_distinct_exit_code() -> None:
    assert set(EXIT_CODES) == set(ErrorCode)
    assert len(set(EXIT_CODES.values())) == len(ErrorCode)
    assert all(code >= 10 for code in EXIT_CODES.values())
    error = EngineError(ErrorCode.STALE_INPUT, "old", {"source": "prices"})
    assert error.to_dict() == {
        "code": "STALE_INPUT",
        "message": "old",
        "details": {"source": "prices"},
    }
    assert error.exit_code == 14
