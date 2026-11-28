"""Unit tests for M1 Indian conventions, time-to-expiry, freshness, and quote filters."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from india_vol_surface.adapters.fixture_adapter import (
    FixtureInstrumentMasterAdapter,
    FixtureMarketDataAdapter,
)
from india_vol_surface.domain.contracts import (
    ChainSnapshot,
    ExpiryCurveInput,
    OptionQuoteRecord,
    OptionRight,
    ensure_utc,
    format_ist,
)
from india_vol_surface.domain.conventions import (
    EligibilityConfig,
    compute_time_to_expiry_act365f,
    expiry_close_utc,
    is_tick_aligned,
    normalize_and_filter_chain,
)
from india_vol_surface.errors import ErrorCode, StaleInputError

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "v1"


def test_expiry_close_ist_to_utc_and_act365f() -> None:
    exp = date(2026, 12, 3)
    exp_utc = expiry_close_utc(exp)
    # 15:30 IST == 10:00 UTC
    assert exp_utc == datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
    assert format_ist(exp_utc).endswith("+05:30")

    as_of = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)
    t_y = compute_time_to_expiry_act365f(as_of, exp)
    assert pytest.approx(t_y, rel=1e-12) == 1.0 / 365.0


def test_naive_timestamp_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ensure_utc(datetime(2026, 11, 27, 6, 0, 0))


def test_tick_alignment_uses_exact_decimal() -> None:
    assert is_tick_aligned(Decimal("125.05"), Decimal("0.05"))
    assert is_tick_aligned(Decimal("125.00"), Decimal("0.05"))
    assert not is_tick_aligned(Decimal("125.03"), Decimal("0.05"))
    assert not is_tick_aligned(Decimal("125.00"), Decimal("0.00"))


def test_missing_bid_never_coerced_to_zero() -> None:
    as_of = datetime(2026, 11, 27, 6, 0, 0, tzinfo=timezone.utc)
    snap = ChainSnapshot(
        snapshot_id="snap-missing-bid",
        effective_date=date(2026, 11, 27),
        as_of=as_of,
        ingestion_time=as_of + timedelta(seconds=1),
        spot=Decimal("24500.00"),
        expiries=[ExpiryCurveInput(expiry_date=date(2026, 12, 31), forward=Decimal("24600.00"))],
        quotes=[
            OptionQuoteRecord(
                quote_id="q-null",
                instrument_id="NSE:NFO:NIFTY:2026-12-31:24500:CE",
                expiry_date=date(2026, 12, 31),
                strike=Decimal("24500.00"),
                right=OptionRight.CE,
                bid=None,
                ask=Decimal("320.00"),
                observation_time=as_of - timedelta(seconds=2),
                ingestion_time=as_of + timedelta(seconds=1),
            )
        ],
    )
    _, eligible, rejections, counts, _ = normalize_and_filter_chain(snap)
    assert eligible[date(2026, 12, 31)] == []
    assert counts["missing_bid_or_ask"] == 1
    assert rejections[0].error_code == ErrorCode.INVALID_PRICE.value


def test_all_stale_quotes_raises_stale_input_error() -> None:
    as_of = datetime(2026, 11, 27, 6, 0, 0, tzinfo=timezone.utc)
    snap = ChainSnapshot(
        snapshot_id="snap-stale",
        effective_date=date(2026, 11, 27),
        as_of=as_of,
        ingestion_time=as_of + timedelta(seconds=1),
        spot=Decimal("24500.00"),
        expiries=[ExpiryCurveInput(expiry_date=date(2026, 12, 31), forward=Decimal("24600.00"))],
        quotes=[
            OptionQuoteRecord(
                quote_id="q-stale-1",
                instrument_id="NSE:NFO:NIFTY:2026-12-31:24500:CE",
                expiry_date=date(2026, 12, 31),
                strike=Decimal("24500.00"),
                right=OptionRight.CE,
                bid=Decimal("310.00"),
                ask=Decimal("315.00"),
                observation_time=as_of - timedelta(seconds=180),
                ingestion_time=as_of + timedelta(seconds=1),
            )
        ],
    )
    with pytest.raises(StaleInputError) as exc_info:
        normalize_and_filter_chain(snap, config=EligibilityConfig(max_quote_age_seconds=30))
    assert exc_info.value.code == ErrorCode.STALE_INPUT


def test_put_call_parity_forward_verified_on_clean_fixture() -> None:
    snap = FixtureMarketDataAdapter(FIXTURE_DIR).load_chain_snapshot(scenario="clean")
    instruments = FixtureInstrumentMasterAdapter(FIXTURE_DIR).load_instruments(
        effective_date=snap.effective_date
    )
    surface_inputs, eligible, _, _, warnings = normalize_and_filter_chain(
        snap, instruments=instruments
    )
    assert len(surface_inputs) == 3
    for exp_date, s_in in surface_inputs.items():
        assert s_in.parity_pairs_used >= 2
        assert s_in.parity_estimated_forward is not None
        rel_diff = abs(float(s_in.parity_estimated_forward) - float(s_in.forward)) / float(
            s_in.forward
        )
        assert rel_diff < 1e-3
        assert len(eligible[exp_date]) >= 7
    assert warnings == []
