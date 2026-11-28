"""Versioned table schemas for provider inputs.

These stand in for the contracts of the prerequisite projects (instrument master, market data,
research fundamentals) while those are still plans. A provider must deliver exactly these
columns and types; anything else is rejected with ``SCHEMA_MISMATCH`` at ingestion.
"""

from __future__ import annotations

from typing import Dict, List

import polars as pl

from factor_engine.errors import EngineError, ErrorCode

INPUT_SCHEMA_VERSION = "1.0.0"

INSTRUMENTS_SCHEMA: Dict[str, pl.DataType] = {
    "instrument_id": pl.String(),
    "exchange": pl.String(),
    "symbol": pl.String(),
    "isin": pl.String(),
    "series": pl.String(),
    "sector": pl.String(),
    "listing_date": pl.Date(),
    "tick_size_paise": pl.Int64(),
    "lot_size": pl.Int64(),
    "currency": pl.String(),
}

SESSIONS_SCHEMA: Dict[str, pl.DataType] = {
    "exchange": pl.String(),
    "trade_date": pl.Date(),
}

PRICES_SCHEMA: Dict[str, pl.DataType] = {
    "instrument_id": pl.String(),
    "trade_date": pl.Date(),
    "close_paise": pl.Int64(),
    "volume": pl.Int64(),
    "traded_value_paise": pl.Int64(),
}

# One row per (instrument, fiscal period, revision). ``published_at_utc`` is when the figures
# were released to the market; it may be null when a source does not carry it.
FUNDAMENTALS_SCHEMA: Dict[str, pl.DataType] = {
    "instrument_id": pl.String(),
    "fiscal_period_end": pl.Date(),
    "period_type": pl.String(),
    "revision": pl.Int64(),
    "published_at_utc": pl.Datetime("us"),
    "ingested_at_utc": pl.Datetime("us"),
    "net_profit_paise": pl.Int64(),
    "book_equity_paise": pl.Int64(),
    "total_debt_paise": pl.Int64(),
    "shares_outstanding": pl.Int64(),
    "currency": pl.String(),
    "unit": pl.String(),
    "source": pl.String(),
}

BENCHMARKS_SCHEMA: Dict[str, pl.DataType] = {
    "benchmark_id": pl.String(),
    "trade_date": pl.Date(),
    "level": pl.Float64(),
}

TABLE_SCHEMAS: Dict[str, Dict[str, pl.DataType]] = {
    "instruments": INSTRUMENTS_SCHEMA,
    "sessions": SESSIONS_SCHEMA,
    "prices": PRICES_SCHEMA,
    "fundamentals": FUNDAMENTALS_SCHEMA,
    "benchmarks": BENCHMARKS_SCHEMA,
}

# Natural keys: rows must be unique on these, and canonical ordering sorts by them.
TABLE_KEYS: Dict[str, List[str]] = {
    "instruments": ["instrument_id"],
    "sessions": ["exchange", "trade_date"],
    "prices": ["instrument_id", "trade_date"],
    "fundamentals": ["instrument_id", "fiscal_period_end", "revision"],
    "benchmarks": ["benchmark_id", "trade_date"],
}


def check_schema(table: str, frame: pl.DataFrame, expected: Dict[str, pl.DataType]) -> None:
    actual = dict(frame.schema)
    if actual == expected:
        return
    missing = sorted(set(expected) - set(actual))
    unexpected = sorted(set(actual) - set(expected))
    wrong_type = {
        name: {"expected": str(expected[name]), "actual": str(actual[name])}
        for name in expected
        if name in actual and actual[name] != expected[name]
    }
    raise EngineError(
        ErrorCode.SCHEMA_MISMATCH,
        f"table '{table}' does not match schema version {INPUT_SCHEMA_VERSION}",
        {
            "table": table,
            "missing_columns": missing,
            "unexpected_columns": unexpected,
            "wrong_types": wrong_type,
        },
    )
