from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pytest

from builders import make_tables, price_matrix, weekdays
from factor_engine.domain.timeutil import UTC
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.market_data import PriceMatrix, TradingCalendar


def test_calendar_lookups() -> None:
    days = weekdays(date(2021, 1, 25), 10)  # Mon 25 Jan .. Fri 5 Feb
    calendar = TradingCalendar(days)
    assert len(calendar) == 10
    assert calendar.index_of(date(2021, 2, 1)) == 5
    assert calendar.first_index_on_or_after(date(2021, 1, 30)) == 5  # a Saturday -> Monday
    assert calendar.first_index_on_or_after(date(2021, 3, 1)) == 10  # past the end
    assert calendar.month_end_indices() == [4, 9]  # Fri 29 Jan, and the final session
    with pytest.raises(EngineError) as excinfo:
        calendar.index_of(date(2021, 1, 30))
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_session_close_is_1530_ist() -> None:
    calendar = TradingCalendar([date(2021, 6, 30)])
    assert calendar.close_time_utc(0) == datetime(2021, 6, 30, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "days",
    [[], [date(2021, 1, 5), date(2021, 1, 4)], [date(2021, 1, 4), date(2021, 1, 4)]],
)
def test_calendar_must_be_non_empty_and_strictly_increasing(days: list) -> None:
    with pytest.raises(EngineError) as excinfo:
        TradingCalendar(days)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_price_matrix_flags_gaps_instead_of_inventing_prices() -> None:
    days = weekdays(date(2021, 1, 4), 5)
    tables = make_tables(
        days=days,
        instrument_specs={"B": {}, "A": {}},
        closes={"A": [1000, 1010, None, None, 1040], "B": [None, 500, 505, 510, 515]},
    )
    matrix = price_matrix(tables)
    assert matrix.instruments == ("A", "B")  # sorted, independent of input order
    a, b = matrix.column("A"), matrix.column("B")
    assert matrix.has_price[:, a].tolist() == [True, True, False, False, True]
    assert matrix.close_paise[:, a].tolist() == [1000, 1010, 0, 0, 1040]
    # The last traded close is carried for valuation only; has_price stays False.
    assert matrix.last_close_paise[:, a].tolist() == [1000, 1010, 1010, 1010, 1040]
    # Before the first trade there is nothing to carry.
    assert matrix.last_close_paise[:, b].tolist() == [0, 500, 505, 510, 515]
    assert matrix.traded_value_paise[1, a] == 100_000 * 1010
    assert matrix.traded_value_paise[2, a] == 0
    assert matrix.close_paise.dtype == np.int64
    with pytest.raises(EngineError):
        matrix.column("Z")


def test_prices_outside_the_master_or_calendar_are_rejected() -> None:
    days = weekdays(date(2021, 1, 4), 3)
    tables = make_tables(days=days, instrument_specs={"A": {}}, closes={"A": [1000, 1010, 1020]})
    calendar = TradingCalendar(days[:2])  # the third price date is not a session
    with pytest.raises(EngineError) as excinfo:
        PriceMatrix.build(tables["prices"], calendar, ["A"])
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
    with pytest.raises(EngineError):
        PriceMatrix.build(tables["prices"], TradingCalendar(days), ["OTHER"])
