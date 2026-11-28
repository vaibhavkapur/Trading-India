"""Required acceptance scenarios explicitly mapped to plan.md Section 5."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from volatility_surface_engine.models import SVIParameters
from volatility_surface_engine.svi import svi_implied_vol

from india_vol_surface.config import EngineSettings
from india_vol_surface.domain.contracts import OptionRight
from india_vol_surface.domain.iv_solver import solve_single_iv
from india_vol_surface.domain.surface import VolatilitySurfaceModel
from india_vol_surface.errors import ErrorCode, ExtrapolationRejectedError, InvalidPriceError
from india_vol_surface.services.engine import SurfaceEngineService

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "v1"


def _service() -> SurfaceEngineService:
    return SurfaceEngineService(settings=EngineSettings(fixture_dir=FIXTURE_DIR))


def test_scenario_1_known_synthetic_vol_recovered_within_tolerance() -> None:
    """Plan requirement: Known synthetic vol recovered within tolerance."""
    svc = _service()
    gt = json.loads((FIXTURE_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    result = svc.build_from_fixture("clean")
    model = VolatilitySurfaceModel(result)

    assert result.is_arbitrage_free is True
    assert len(result.fits) == 3

    for fit in result.fits:
        gt_slice = gt["svi_by_expiry"][fit.expiry_date.isoformat()]
        gt_params = SVIParameters(
            a=gt_slice["a"],
            b=gt_slice["b"],
            rho=gt_slice["rho"],
            m=gt_slice["m"],
            sigma=gt_slice["sigma"],
        )
        t_y = fit.time_to_expiry_years
        # 1a. IV inversion error on every market quote < 5 bps (0.0005)
        for pt in fit.iv_points:
            true_iv = float(svi_implied_vol(np.array([pt.log_moneyness]), t_y, gt_params)[0])
            assert abs(pt.implied_vol - true_iv) < 5e-4

        # 1b. Fitted smile error across held-out interior strikes < 10 bps (0.001)
        for k_val in np.linspace(fit.k_min + 0.005, fit.k_max - 0.005, 11):
            true_iv = float(svi_implied_vol(np.array([float(k_val)]), t_y, gt_params)[0])
            q = model.query(expiry_years=t_y, log_moneyness=float(k_val))
            assert abs(q.implied_vol - true_iv) < 1e-3


def test_scenario_2_invalid_price_rejected() -> None:
    """Plan requirement: Invalid price rejected."""
    with pytest.raises(InvalidPriceError) as exc_info:
        solve_single_iv(
            price=Decimal("5.00"),
            forward=Decimal("24500.00"),
            strike=Decimal("23300.00"),
            time_to_expiry=30.0 / 365.0,
            discount_factor=0.995,
            right=OptionRight.CE,
        )
    assert exc_info.value.code == ErrorCode.INVALID_PRICE

    svc = _service()
    arb_res = svc.build_from_fixture("arbitrage")
    by_id = {r.quote_id: r for r in arb_res.rejections}
    assert by_id["ARB-BAD-INTRINSIC"].reason == "intrinsic_or_solver_bound_violation"
    assert by_id["ARB-BAD-CROSSED"].reason == "crossed_quote"
    assert by_id["ARB-BAD-MISSING-BID"].reason == "missing_bid_or_ask"


def test_scenario_3_no_extrapolation_without_label() -> None:
    """Plan requirement: No extrapolation without label."""
    svc = _service()
    res = svc.build_from_fixture("clean")
    t_near = res.fits[0].time_to_expiry_years

    with pytest.raises(ExtrapolationRejectedError):
        svc.query_surface(
            res.surface_id,
            expiry_years=t_near,
            strike=Decimal("32000.00"),
            allow_extrapolation=False,
        )

    labelled = svc.query_surface(
        res.surface_id,
        expiry_years=t_near,
        strike=Decimal("32000.00"),
        allow_extrapolation=True,
    )
    assert labelled.extrapolated is True
    assert "strike" in labelled.extrapolation_axes
    assert labelled.extrapolation_warning is not None


def test_scenario_4_sparse_expiry_flagged() -> None:
    """Plan requirement: Sparse expiry flagged."""
    svc = _service()
    sparse_res = svc.build_from_fixture("sparse")

    assert sparse_res.has_sparse_expiries is True
    flagged = {
        sd.expiry_date.isoformat(): sd for sd in sparse_res.sparse_diagnostics if sd.is_sparse
    }
    assert "2027-01-28" in flagged
    far_diag = flagged["2027-01-28"]
    assert far_diag.uncertainty_level == "high"
    assert far_diag.quote_count < far_diag.min_recommended_quotes
    assert far_diag.bootstrap_iv_ci95_halfwidth_max is not None
    # Verify stale quote on sparse chain was also explicitly rejected
    assert sparse_res.rejection_counts.get("stale_quote", 0) >= 1


def test_scenario_5_detected_arbitrage_violations_reported_not_hidden() -> None:
    """Plan requirement: Detected arbitrage violations reported instead of hidden."""
    svc = _service()
    arb_res = svc.build_from_fixture("arbitrage")

    assert arb_res.has_arbitrage_violations is True
    assert arb_res.is_arbitrage_free is False
    violations = [d for d in arb_res.arbitrage_diagnostics if d.severity == "violation"]
    assert len(violations) >= 2
    assert any("butterfly" in v.kind.value for v in violations)
    assert any("calendar" in v.kind.value for v in violations)
