"""Builders for small hand-made datasets in the fixture layout.

Tests that need to know the right answer build their own tiny market here instead of reading
it off the generated fixture.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

import polars as pl

from factor_engine.adapters.fixture_generator import BENCHMARK_ID, write_dataset
from factor_engine.adapters.fixture_provider import FixtureDataProvider
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import (
    OBSERVATION_FRAME_SCHEMA,
    STATUS_MISSING,
    STATUS_OK,
    FactorObservationSet,
    UniverseSnapshot,
)
from factor_engine.domain.money import stable_id
from factor_engine.domain.schemas import TABLE_SCHEMAS
from factor_engine.domain.timeutil import UTC
from factor_engine.services.market_data import PriceMatrix, TradingCalendar
from factor_engine.services.ranking import RankingResult

EXCHANGE = "NSE"


def weekdays(start: date, count: int) -> List[date]:
    days: List[date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def instruments_frame(specs: Mapping[str, Mapping[str, Any]]) -> pl.DataFrame:
    """``specs`` maps instrument ID to overrides of sector, series, listing_date, lot_size."""
    rows = [
        {
            "instrument_id": instrument,
            "exchange": EXCHANGE,
            "symbol": instrument.replace("-", ""),
            "isin": f"ZZTEST{index:05d}0",
            "series": spec.get("series", "EQ"),
            "sector": spec.get("sector", "ALPHA"),
            "listing_date": spec.get("listing_date", date(2010, 1, 4)),
            "tick_size_paise": 5,
            "lot_size": spec.get("lot_size", 1),
            "currency": "INR",
        }
        for index, (instrument, spec) in enumerate(sorted(specs.items()))
    ]
    return pl.DataFrame(rows, schema=TABLE_SCHEMAS["instruments"])


def sessions_frame(days: Sequence[date]) -> pl.DataFrame:
    return pl.DataFrame(
        {"exchange": [EXCHANGE] * len(days), "trade_date": list(days)},
        schema=TABLE_SCHEMAS["sessions"],
    )


def prices_frame(
    days: Sequence[date],
    closes: Mapping[str, Sequence[Optional[int]]],
    volume: Optional[Mapping[str, int]] = None,
) -> pl.DataFrame:
    """``closes[instrument][i]`` is the close in paise on ``days[i]``; ``None`` = no trade."""
    rows = []
    for instrument, series in sorted(closes.items()):
        if len(series) != len(days):
            raise ValueError(f"{instrument}: need one close (or None) per session")
        shares = (volume or {}).get(instrument, 100_000)
        for day, close in zip(days, series):
            if close is not None:
                rows.append(
                    {
                        "instrument_id": instrument,
                        "trade_date": day,
                        "close_paise": close,
                        "volume": shares,
                        "traded_value_paise": shares * close,
                    }
                )
    return pl.DataFrame(rows, schema=TABLE_SCHEMAS["prices"])


def quarter_row(
    instrument: str,
    period: date,
    *,
    revision: int = 0,
    published: Optional[datetime] = None,
    publish_lag_days: Optional[int] = 40,
    net_profit: Optional[int] = 5_000_000_00,
    book: Optional[int] = 100_000_000_00,
    debt: Optional[int] = 40_000_000_00,
    shares: int = 1_000_000,
) -> Dict[str, Any]:
    """One fundamentals row; money in paise. ``publish_lag_days=None`` leaves the release
    timestamp null (the fallback lag then applies)."""
    if published is None and publish_lag_days is not None:
        published = datetime.combine(period + timedelta(days=publish_lag_days), time(6, 30))
    return {
        "instrument_id": instrument,
        "fiscal_period_end": period,
        "period_type": "Q",
        "revision": revision,
        "published_at_utc": published,
        "ingested_at_utc": datetime.combine(period + timedelta(days=90), time(0, 0)),
        "net_profit_paise": net_profit,
        "book_equity_paise": book,
        "total_debt_paise": debt,
        "shares_outstanding": shares,
        "currency": "INR",
        "unit": "paise",
        "source": "hand-made",
    }


def fundamentals_frame(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(list(rows), schema=TABLE_SCHEMAS["fundamentals"])


def benchmarks_frame(
    days: Sequence[date], levels: Optional[Sequence[float]] = None
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "benchmark_id": [BENCHMARK_ID] * len(days),
            "trade_date": list(days),
            "level": list(levels) if levels is not None else [1000.0 + i for i in range(len(days))],
        },
        schema=TABLE_SCHEMAS["benchmarks"],
    )


def make_tables(
    *,
    days: Sequence[date],
    instrument_specs: Mapping[str, Mapping[str, Any]],
    closes: Mapping[str, Sequence[Optional[int]]],
    fundamental_rows: Sequence[Mapping[str, Any]] = (),
    volume: Optional[Mapping[str, int]] = None,
    levels: Optional[Sequence[float]] = None,
) -> Dict[str, pl.DataFrame]:
    return {
        "instruments": instruments_frame(instrument_specs),
        "sessions": sessions_frame(days),
        "prices": prices_frame(days, closes, volume),
        "fundamentals": fundamentals_frame(fundamental_rows),
        "benchmarks": benchmarks_frame(days, levels),
    }


def write_and_load(directory: Path, tables: Dict[str, pl.DataFrame]) -> FixtureDataProvider:
    """Write ``tables`` as a synthetic dataset with a consistent manifest and load it back."""
    write_dataset(directory, tables, seed=None)
    return FixtureDataProvider(directory)


def price_matrix(tables: Mapping[str, pl.DataFrame]) -> PriceMatrix:
    calendar = TradingCalendar(tables["sessions"]["trade_date"].to_list())
    return PriceMatrix.build(
        tables["prices"], calendar, tables["instruments"]["instrument_id"].to_list()
    )


AS_OF = datetime(2021, 6, 30, 10, 0, tzinfo=UTC)


def universe_of(sectors: Mapping[str, str], as_of: datetime = AS_OF) -> UniverseSnapshot:
    members = tuple(sorted(sectors))
    return UniverseSnapshot(
        snapshot_id=stable_id("uni", "hand-made", ",".join(f"{m}:{sectors[m]}" for m in members)),
        as_of=as_of,
        dataset_id="hand-made",
        rules={"rules_version": "test"},
        members=members,
        sectors=dict(sectors),
        exclusions={},
    ).validate()


def observation_set(
    values: Mapping[str, Mapping[str, Optional[float]]], as_of: datetime = AS_OF
) -> FactorObservationSet:
    """``values[instrument][factor_id]``; a descriptor that is absent or ``None`` is MISSING."""
    naive = as_of.replace(tzinfo=None)
    rows = []
    for instrument in sorted(values):
        for factor_id in fd.FACTOR_IDS:
            value = values[instrument].get(factor_id)
            rows.append(
                {
                    "observation_id": f"obs_{instrument}_{factor_id}",
                    "instrument_id": instrument,
                    "factor_id": factor_id,
                    "factor_version": fd.DEFINITIONS_BY_ID[factor_id].version,
                    "as_of_utc": naive,
                    "value": value,
                    "unit": fd.DEFINITIONS_BY_ID[factor_id].unit,
                    "available_at_utc": None if value is None else naive,
                    "status": STATUS_MISSING if value is None else STATUS_OK,
                    "missing_reason": fd.REASON_NULL_INPUT if value is None else None,
                    "source": "hand-made",
                }
            )
    frame = pl.DataFrame(rows, schema=OBSERVATION_FRAME_SCHEMA)
    return FactorObservationSet(as_of=as_of, dataset_id="hand-made", frame=frame).validate()


def ranking_of(
    order: Sequence[str], sectors: Mapping[str, str], unranked: Sequence[str] = ()
) -> RankingResult:
    """A ranking with ``order[0]`` ranked first. Only the columns portfolio construction reads."""
    names = [*order, *unranked]
    frame = pl.DataFrame(
        {
            "instrument_id": names,
            "sector": [sectors[n] for n in names],
            "rank": [*range(1, len(order) + 1), *([None] * len(unranked))],
        },
        schema={"instrument_id": pl.String, "sector": pl.String, "rank": pl.Int64},
    )
    return RankingResult(
        as_of=AS_OF, universe_snapshot_id="uni_hand_made", frame=frame, diagnostics={}
    )
