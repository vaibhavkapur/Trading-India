"""The point-in-time rule for fundamentals, on a hand-made dataset.

Instrument A: the December-2020 quarter is restated on 2021-06-15 at 12:30 UTC.
Instrument B: no release timestamps at all (fallback lag applies; its restatement is undatable).
Instrument C: three revisions released out of numerical order.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional

import polars as pl
import pytest

from builders import make_tables, quarter_row, weekdays, write_and_load
from factor_engine.adapters.fixture_provider import PIT_FRAME_SCHEMA, FixtureDataProvider
from factor_engine.domain.timeutil import UTC
from factor_engine.errors import EngineError, ErrorCode

Q4 = date(2020, 12, 31)
Q1 = date(2021, 3, 31)
FALLBACK_LAG_DAYS = 60


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def provider(tmp_path_factory: pytest.TempPathFactory) -> FixtureDataProvider:
    days = weekdays(date(2021, 1, 4), 5)
    rows = [
        quarter_row("A", Q4, published=datetime(2021, 2, 10, 6, 30), net_profit=100),
        quarter_row("A", Q4, revision=1, published=datetime(2021, 6, 15, 12, 30), net_profit=125),
        quarter_row("B", Q1, publish_lag_days=None, net_profit=200),
        quarter_row("B", Q1, revision=1, publish_lag_days=None, net_profit=999),
        quarter_row("C", Q4, published=datetime(2021, 5, 1, 6, 30), net_profit=300),
        quarter_row("C", Q4, revision=1, published=datetime(2021, 5, 20, 6, 30), net_profit=310),
        quarter_row("C", Q4, revision=2, published=datetime(2021, 5, 10, 6, 30), net_profit=320),
    ]
    tables = make_tables(
        days=days,
        instrument_specs={"A": {}, "B": {}, "C": {}},
        closes={name: [1000] * 5 for name in "ABC"},
        fundamental_rows=rows,
    )
    directory: Path = tmp_path_factory.mktemp("pit")
    return write_and_load(directory, tables)


def known(
    provider: FixtureDataProvider, instrument: str, decision_time: datetime
) -> Optional[Dict[str, Any]]:
    frame = provider.fundamentals_as_of(decision_time, FALLBACK_LAG_DAYS)
    rows = frame.filter(pl.col("instrument_id") == instrument).to_dicts()
    assert len(rows) <= 1, "one row per fiscal period"
    return rows[0] if rows else None


def test_nothing_is_known_before_first_release(provider: FixtureDataProvider) -> None:
    assert known(provider, "A", utc(2021, 2, 10, 6, 29, 59)) is None
    row = known(provider, "A", utc(2021, 2, 10, 6, 30))  # the release instant itself counts
    assert row is not None and row["revision"] == 0 and row["net_profit_paise"] == 100


def test_restatement_is_not_used_before_its_release(provider: FixtureDataProvider) -> None:
    for decision_time in (
        utc(2021, 6, 14, 10, 0),
        utc(2021, 6, 15, 10, 0),  # 15:30 IST on the release day, before the 12:30 UTC release
        utc(2021, 6, 15, 12, 29, 59),
    ):
        row = known(provider, "A", decision_time)
        assert row is not None
        assert (row["revision"], row["net_profit_paise"]) == (0, 100), decision_time
        assert row["available_at_utc"] == datetime(2021, 2, 10, 6, 30)


def test_restatement_is_used_from_its_release(provider: FixtureDataProvider) -> None:
    for decision_time in (utc(2021, 6, 15, 12, 30), utc(2021, 6, 16, 10, 0)):
        row = known(provider, "A", decision_time)
        assert row is not None
        assert (row["revision"], row["net_profit_paise"]) == (1, 125), decision_time
        assert row["available_at_utc"] == datetime(2021, 6, 15, 12, 30)
        assert row["availability_estimated"] is False


def test_missing_release_time_falls_back_to_period_end_plus_lag(
    provider: FixtureDataProvider,
) -> None:
    # 31 March + 60 days is 30 May; the row counts as public from 00:00 UTC the next day.
    assert known(provider, "B", utc(2021, 5, 30, 23, 59, 59)) is None
    row = known(provider, "B", utc(2021, 5, 31, 0, 0))
    assert row is not None
    assert row["available_at_utc"] == datetime(2021, 5, 31, 0, 0)
    assert row["availability_estimated"] is True
    longer = provider.fundamentals_as_of(utc(2021, 5, 31, 0, 0), 90)
    assert longer.filter(pl.col("instrument_id") == "B").height == 0


def test_undatable_restatement_is_never_used(provider: FixtureDataProvider) -> None:
    row = known(provider, "B", utc(2030, 1, 1))
    assert row is not None
    assert (row["revision"], row["net_profit_paise"]) == (0, 200)


def test_most_recently_released_revision_wins(provider: FixtureDataProvider) -> None:
    expectations = [
        (utc(2021, 5, 5), 0, 300),
        (utc(2021, 5, 15), 2, 320),  # revision 2 was released before revision 1
        (utc(2021, 6, 1), 1, 310),
    ]
    for decision_time, revision, profit in expectations:
        row = known(provider, "C", decision_time)
        assert row is not None
        assert (row["revision"], row["net_profit_paise"]) == (revision, profit), decision_time


def test_point_in_time_frame_follows_its_schema(provider: FixtureDataProvider) -> None:
    frame = provider.fundamentals_as_of(utc(2021, 7, 1), FALLBACK_LAG_DAYS)
    assert dict(frame.schema) == PIT_FRAME_SCHEMA
    assert frame["instrument_id"].to_list() == ["A", "B", "C"]
    assert frame.filter(pl.col("available_at_utc") > datetime(2021, 7, 1)).height == 0


def test_lookahead_baseline_ignores_release_times(provider: FixtureDataProvider) -> None:
    naive = provider.fundamentals_latest_unsafe(date(2021, 1, 31))
    assert naive["instrument_id"].to_list() == ["A", "C"]  # B's period has not ended yet
    assert naive["revision"].to_list() == [1, 2]
    assert dict(naive.schema) == PIT_FRAME_SCHEMA


def test_coverage_counts_what_was_withheld(provider: FixtureDataProvider) -> None:
    coverage = provider.pit_coverage(utc(2021, 5, 15), FALLBACK_LAG_DAYS)
    assert coverage == {
        "total_rows": 7,
        "restatements_without_release_time": 1,  # B revision 1
        "not_yet_released": 3,  # A rev 1, C rev 1, and B rev 0 (fallback not reached)
        "release_time_estimated": 1,  # B revision 0
    }


def test_naive_decision_time_is_rejected(provider: FixtureDataProvider) -> None:
    with pytest.raises(EngineError) as excinfo:
        provider.fundamentals_as_of(datetime(2021, 6, 15, 10, 0), FALLBACK_LAG_DAYS)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
