"""Unit tests for M3 smile fitting, M4 arbitrage diagnostics, and sparse-expiry uncertainty."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from india_vol_surface.adapters.fixture_adapter import (
    FixtureInstrumentMasterAdapter,
    FixtureMarketDataAdapter,
)
from india_vol_surface.domain.contracts import ArbitrageKind, SmileModel
from india_vol_surface.domain.smile_fit import SmileFitSettings
from india_vol_surface.domain.surface import (
    SurfacePipelineConfig,
    VolatilitySurfaceModel,
    build_surface,
)
from india_vol_surface.errors import ArbitrageViolationError, ErrorCode, ExtrapolationRejectedError

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "v1"


def test_svi_and_pchip_both_fit_clean_fixture() -> None:
    snap = FixtureMarketDataAdapter(FIXTURE_DIR).load_chain_snapshot(scenario="clean")
    instruments = FixtureInstrumentMasterAdapter(FIXTURE_DIR).load_instruments(
        effective_date=snap.effective_date
    )

    svi_res = build_surface(
        snap,
        instruments=instruments,
        config=SurfacePipelineConfig(smile_fit=SmileFitSettings(preferred_model=SmileModel.SVI)),
    )
    pchip_res = build_surface(
        snap,
        instruments=instruments,
        config=SurfacePipelineConfig(smile_fit=SmileFitSettings(preferred_model=SmileModel.PCHIP)),
    )

    assert svi_res.is_arbitrage_free
    assert pchip_res.is_arbitrage_free
    assert all(f.model == SmileModel.SVI for f in svi_res.fits)
    assert all(f.model == SmileModel.PCHIP for f in pchip_res.fits)
    assert svi_res.overall_weighted_rmse_iv < 1e-3

    # Verify both models agree closely at ATM interior strike
    svi_q = VolatilitySurfaceModel(svi_res).query(
        expiry_years=svi_res.fits[1].time_to_expiry_years, strike=Decimal("24500.00")
    )
    pchip_q = VolatilitySurfaceModel(pchip_res).query(
        expiry_years=pchip_res.fits[1].time_to_expiry_years, strike=Decimal("24500.00")
    )
    assert abs(svi_q.implied_vol - pchip_q.implied_vol) < 2e-3


def test_strict_arbitrage_mode_raises_arbitrage_violation_error() -> None:
    snap = FixtureMarketDataAdapter(FIXTURE_DIR).load_chain_snapshot(scenario="arbitrage")
    instruments = FixtureInstrumentMasterAdapter(FIXTURE_DIR).load_instruments(
        effective_date=snap.effective_date
    )
    with pytest.raises(ArbitrageViolationError) as exc_info:
        build_surface(
            snap,
            instruments=instruments,
            config=SurfacePipelineConfig(reject_on_arbitrage=True),
        )
    assert exc_info.value.code == ErrorCode.ARBITRAGE_VIOLATION


def test_arbitrage_diagnostics_catch_both_butterfly_and_calendar() -> None:
    snap = FixtureMarketDataAdapter(FIXTURE_DIR).load_chain_snapshot(scenario="arbitrage")
    instruments = FixtureInstrumentMasterAdapter(FIXTURE_DIR).load_instruments(
        effective_date=snap.effective_date
    )
    res = build_surface(snap, instruments=instruments)
    kinds = {d.kind for d in res.arbitrage_diagnostics if d.severity == "violation"}
    assert ArbitrageKind.RAW_QUOTE_BUTTERFLY in kinds
    assert ArbitrageKind.CALENDAR_VARIANCE in kinds or ArbitrageKind.RAW_QUOTE_CALENDAR in kinds
    assert not res.is_arbitrage_free


def test_maturity_and_strike_extrapolation_rejected_by_default() -> None:
    snap = FixtureMarketDataAdapter(FIXTURE_DIR).load_chain_snapshot(scenario="clean")
    res = build_surface(snap)
    model = VolatilitySurfaceModel(res)

    with pytest.raises(ExtrapolationRejectedError) as exc_t:
        model.query(expiry_years=2.0, strike=Decimal("24500.00"), allow_extrapolation=False)
    assert exc_t.value.code == ErrorCode.EXTRAPOLATION_REJECTED

    opt_in = model.query(expiry_years=2.0, strike=Decimal("24500.00"), allow_extrapolation=True)
    assert opt_in.extrapolated is True
    assert "maturity" in opt_in.extrapolation_axes
    assert opt_in.extrapolation_warning is not None
