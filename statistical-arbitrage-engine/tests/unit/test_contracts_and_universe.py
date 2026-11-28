"""Unit tests for domain contracts, config validation, redaction, and M1 universe filtering."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.config import (
    BacktestConfig,
    ExecutionMode,
    RunConfig,
    UniverseFilterConfig,
)
from stat_arb.domain.contracts import BarRecord, BorrowAvailabilityRecord, InstrumentRecord
from stat_arb.domain.validation import validate_bar, validate_borrow, validate_instrument
from stat_arb.errors import ErrorCode, StatArbError
from stat_arb.observability import StructuredLogger, redact_value
from stat_arb.services.universe import build_point_in_time_universe

pytestmark = pytest.mark.unit


def _utc(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 10, 0, 0, tzinfo=timezone.utc)


def test_config_rejects_live_read_only_without_consent() -> None:
    cfg = RunConfig(mode=ExecutionMode.LIVE_READ_ONLY, explicit_live_consent=False)
    with pytest.raises(StatArbError) as exc_info:
        cfg.validate()
    assert exc_info.value.code == ErrorCode.PERMISSION_DENIED


def test_config_rejects_bad_schema_and_zscore_order() -> None:
    bad_schema = RunConfig(config_version="9.9.9")
    with pytest.raises(StatArbError) as exc_info:
        bad_schema.validate()
    assert exc_info.value.code == ErrorCode.SCHEMA_VERSION_MISMATCH

    bad_z = RunConfig(backtest=BacktestConfig(entry_zscore=1.0, exit_zscore=1.5))
    with pytest.raises(StatArbError) as exc_info2:
        bad_z.validate()
    assert exc_info2.value.code == ErrorCode.CONFIG_INVALID


def test_bar_validation_preserves_none_and_rejects_bad_bounds() -> None:
    valid_missing = BarRecord(
        instrument_id="NSE_EQ:IN0000000001",
        trade_date=date(2025, 1, 2),
        open_inr=None,
        high_inr=None,
        low_inr=None,
        close_inr=None,
        adj_close_inr=None,
        volume=None,
        turnover_inr=None,
        is_suspended=False,
        source="fixture",
        observation_time_utc=_utc(2025, 1, 2),
        ingestion_time_utc=_utc(2025, 1, 2),
    )
    validate_bar(valid_missing)

    bad_hl = BarRecord(
        instrument_id="NSE_EQ:IN0000000001",
        trade_date=date(2025, 1, 2),
        open_inr=Decimal("100.00"),
        high_inr=Decimal("99.00"),
        low_inr=Decimal("101.00"),
        close_inr=Decimal("100.00"),
        adj_close_inr=Decimal("100.00"),
        volume=100,
        turnover_inr=Decimal("10000.00"),
        is_suspended=False,
        source="fixture",
        observation_time_utc=_utc(2025, 1, 2),
        ingestion_time_utc=_utc(2025, 1, 2),
    )
    with pytest.raises(StatArbError) as exc_info:
        validate_bar(bad_hl)
    assert exc_info.value.code == ErrorCode.INVALID_INPUT


def test_instrument_and_borrow_validation_checks_invariants() -> None:
    bad_inst = InstrumentRecord(
        instrument_id="NSE_EQ:1",
        isin="IN0000000001",
        exchange="NSE",
        segment="NSE_EQ",
        trading_symbol="TEST",
        sector="IT",
        tick_size_inr=Decimal("-0.05"),
        lot_size=1,
        listing_date=date(2020, 1, 1),
        delisting_date=None,
        effective_date=date(2025, 1, 1),
        source="fixture",
        observation_time_utc=_utc(2025, 1, 1),
        ingestion_time_utc=_utc(2025, 1, 1),
    )
    with pytest.raises(StatArbError) as exc_info:
        validate_instrument(bad_inst)
    assert exc_info.value.code == ErrorCode.INVALID_INPUT

    bad_borrow = BorrowAvailabilityRecord(
        instrument_id="NSE_EQ:1",
        effective_date=date(2025, 1, 1),
        slbm_eligible=True,
        borrow_available=True,
        borrow_fee_bps_annual=Decimal("-50"),
        max_short_qty=100,
        recall_risk="LOW",
        source="fixture",
        observation_time_utc=_utc(2025, 1, 1),
        ingestion_time_utc=_utc(2025, 1, 1),
    )
    with pytest.raises(StatArbError) as exc_info2:
        validate_borrow(bad_borrow)
    assert exc_info2.value.code == ErrorCode.INVALID_INPUT


def test_structured_logger_redacts_secrets_and_account_ids() -> None:
    logger = StructuredLogger("test_redaction")
    synthetic_bearer = "Bearer " + "x" * 28
    rec = logger.info(
        "auth_check",
        api_key="synthetic_dummy_key",
        access_token=synthetic_bearer,
        account_id="ACC99999",
        safe_metric=42,
    )
    fields = rec["fields"]
    assert fields["api_key"] == "[REDACTED]"
    assert fields["access_token"] == "[REDACTED]"
    assert fields["account_id"] == "[REDACTED]"
    assert fields["safe_metric"] == 42
    assert redact_value("note", f"Header {synthetic_bearer}") == "Header [REDACTED]"


def test_point_in_time_universe_filters_and_no_survivorship_bias(
    fixture_adapter: DuckDBFixtureAdapter,
) -> None:
    dates = fixture_adapter.get_trading_dates()
    cfg = UniverseFilterConfig()

    # Early snapshot (day 179): ENERGY_DELIST is still listed (delists at day 260)
    early_snap = build_point_in_time_universe(
        fixture_adapter, fixture_adapter, dates[179], dates[0], cfg
    )
    early_symbols = {i.trading_symbol for i in early_snap.eligible_instruments}
    assert "BANK_ALPHA" in early_symbols
    assert "ENERGY_DELIST" in early_symbols
    assert "ENERGY_ILLIQ" in early_snap.excluded_reasons
    assert "LOW_LIQUIDITY_ADV" in early_snap.excluded_reasons["ENERGY_ILLIQ"]
    assert "ENERGY_MISSING" in early_snap.excluded_reasons
    assert "MISSING_DATA_EXCEEDED" in early_snap.excluded_reasons["ENERGY_MISSING"]
    assert "ENERGY_FO_ONLY" in early_snap.excluded_reasons
    assert "UNSUPPORTED_SEGMENT" in early_snap.excluded_reasons["ENERGY_FO_ONLY"]
    assert "ENERGY_NEWIPO" in early_snap.excluded_reasons
    assert "NOT_YET_LISTED" in early_snap.excluded_reasons["ENERGY_NEWIPO"]

    # Late snapshot (day 350): ENERGY_DELIST is now delisted and excluded
    late_snap = build_point_in_time_universe(
        fixture_adapter, fixture_adapter, dates[350], dates[170], cfg
    )
    assert "ENERGY_DELIST" in late_snap.excluded_reasons
    assert "DELISTED" in late_snap.excluded_reasons["ENERGY_DELIST"]
