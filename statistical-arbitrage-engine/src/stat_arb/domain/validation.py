"""Boundary validation for ingested contracts and strict lookahead guards."""

from __future__ import annotations

import math
from datetime import date, timezone
from decimal import Decimal
from typing import Iterable, Sequence

from stat_arb import SCHEMA_VERSION
from stat_arb.domain.contracts import (
    BarRecord,
    BorrowAvailabilityRecord,
    InstrumentRecord,
)
from stat_arb.errors import ErrorCode, StatArbError, require


def validate_schema_version(version: str, contract_name: str) -> None:
    require(
        version == SCHEMA_VERSION,
        ErrorCode.SCHEMA_VERSION_MISMATCH,
        f"{contract_name} schema_version '{version}' does not match '{SCHEMA_VERSION}'",
        contract=contract_name,
        found=version,
        expected=SCHEMA_VERSION,
    )


def validate_instrument(record: InstrumentRecord) -> None:
    validate_schema_version(record.schema_version, "InstrumentRecord")
    require(bool(record.instrument_id), ErrorCode.INVALID_INPUT, "instrument_id must be non-empty")
    require(bool(record.isin), ErrorCode.INVALID_INPUT, "isin must be non-empty")
    require(bool(record.trading_symbol), ErrorCode.INVALID_INPUT, "trading_symbol is required")
    require(
        record.tick_size_inr > Decimal("0"),
        ErrorCode.INVALID_INPUT,
        "tick_size_inr must be positive",
        instrument_id=record.instrument_id,
    )
    require(
        record.lot_size >= 1,
        ErrorCode.INVALID_INPUT,
        "lot_size must be >= 1",
        instrument_id=record.instrument_id,
    )
    if record.delisting_date is not None:
        require(
            record.delisting_date >= record.listing_date,
            ErrorCode.INVALID_INPUT,
            "delisting_date cannot precede listing_date",
            instrument_id=record.instrument_id,
        )
    require(
        record.observation_time_utc.tzinfo == timezone.utc,
        ErrorCode.INVALID_INPUT,
        "observation_time_utc must be timezone-aware UTC",
        instrument_id=record.instrument_id,
    )
    require(
        record.ingestion_time_utc.tzinfo == timezone.utc,
        ErrorCode.INVALID_INPUT,
        "ingestion_time_utc must be timezone-aware UTC",
        instrument_id=record.instrument_id,
    )


def validate_bar(record: BarRecord) -> None:
    validate_schema_version(record.schema_version, "BarRecord")
    require(bool(record.instrument_id), ErrorCode.INVALID_INPUT, "instrument_id must be non-empty")
    for name, price in (
        ("open_inr", record.open_inr),
        ("high_inr", record.high_inr),
        ("low_inr", record.low_inr),
        ("close_inr", record.close_inr),
        ("adj_close_inr", record.adj_close_inr),
    ):
        if price is not None:
            require(
                price.is_finite() and price > Decimal("0"),
                ErrorCode.INVALID_INPUT,
                f"{name} must be finite and positive when present",
                instrument_id=record.instrument_id,
                trade_date=record.trade_date.isoformat(),
            )
    if (
        record.high_inr is not None
        and record.low_inr is not None
        and record.high_inr < record.low_inr
    ):
        raise StatArbError(
            ErrorCode.INVALID_INPUT,
            "high_inr cannot be less than low_inr",
            instrument_id=record.instrument_id,
            trade_date=record.trade_date.isoformat(),
        )
    if record.volume is not None:
        require(
            record.volume >= 0,
            ErrorCode.INVALID_INPUT,
            "volume cannot be negative",
            instrument_id=record.instrument_id,
        )
    if record.turnover_inr is not None:
        require(
            record.turnover_inr.is_finite() and record.turnover_inr >= Decimal("0"),
            ErrorCode.INVALID_INPUT,
            "turnover_inr must be finite and non-negative when present",
            instrument_id=record.instrument_id,
        )
    require(
        record.observation_time_utc.tzinfo == timezone.utc,
        ErrorCode.INVALID_INPUT,
        "bar observation_time_utc must be UTC",
    )
    require(
        record.ingestion_time_utc.tzinfo == timezone.utc,
        ErrorCode.INVALID_INPUT,
        "bar ingestion_time_utc must be UTC",
    )


def validate_borrow(record: BorrowAvailabilityRecord) -> None:
    validate_schema_version(record.schema_version, "BorrowAvailabilityRecord")
    require(bool(record.instrument_id), ErrorCode.INVALID_INPUT, "instrument_id must be non-empty")
    if record.borrow_fee_bps_annual is not None:
        require(
            record.borrow_fee_bps_annual.is_finite()
            and record.borrow_fee_bps_annual >= Decimal("0"),
            ErrorCode.INVALID_INPUT,
            "borrow_fee_bps_annual must be finite and non-negative when present",
            instrument_id=record.instrument_id,
        )
    if record.max_short_qty is not None:
        require(
            record.max_short_qty >= 0,
            ErrorCode.INVALID_INPUT,
            "max_short_qty must be non-negative when present",
            instrument_id=record.instrument_id,
        )
    require(
        record.recall_risk in {"LOW", "MEDIUM", "HIGH", "UNKNOWN"},
        ErrorCode.INVALID_INPUT,
        f"Invalid recall_risk '{record.recall_risk}'",
        instrument_id=record.instrument_id,
    )


def assert_no_lookahead(dates: Iterable[date], train_end: date, context: str) -> None:
    """Hard guard proving no observation after ``train_end`` enters training/fitting."""
    future = [d for d in dates if d > train_end]
    if future:
        raise StatArbError(
            ErrorCode.LOOKAHEAD_VIOLATION,
            f"Lookahead violation in {context}: observed date {max(future).isoformat()} > train_end {train_end.isoformat()}",
            context=context,
            train_end=train_end.isoformat(),
            max_observed=max(future).isoformat(),
            future_count=len(future),
        )


def assert_finite_series(values: Sequence[float], label: str) -> None:
    if any(not math.isfinite(v) for v in values):
        raise StatArbError(
            ErrorCode.INVALID_INPUT,
            f"Non-finite values found in {label}; missing values must be filtered explicitly",
            label=label,
        )
