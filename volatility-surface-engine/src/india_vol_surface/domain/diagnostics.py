"""M4: Static arbitrage diagnostics (butterfly & calendar) and sparse-data uncertainty."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import List, Mapping, Optional, Tuple

import numpy as np
from scipy.interpolate import PchipInterpolator
from volatility_surface_engine.arbitrage import check_surface_arbitrage
from volatility_surface_engine.black76 import black76_price
from volatility_surface_engine.models import (
    ArbitrageConfig,
    SliceCalibrationResult,
    SVIParameters,
)

from india_vol_surface.domain.contracts import (
    ArbitrageDiagnostic,
    ArbitrageKind,
    IVPoint,
    SmileModel,
    SparseExpiryDiagnostic,
    SurfaceFit,
    SurfaceInput,
)
from india_vol_surface.domain.smile_fit import (
    evaluate_smile_durrleman,
    evaluate_smile_total_variance,
)


@dataclass(frozen=True)
class DiagnosticsSettings:
    """Thresholds for arbitrage diagnostics and sparse-expiry flagging."""

    k_grid_points: int = 81
    t_grid_points: int = 25
    butterfly_density_tol: float = -1e-6
    butterfly_call_convexity_tol: float = -1e-6
    calendar_variance_tol: float = -1e-8
    raw_butterfly_tol_inr: float = -1e-4
    raw_calendar_variance_tol: float = -1e-6
    sparse_min_quotes: int = 7
    sparse_min_k_span: float = 0.06
    sparse_max_k_gap: float = 0.05
    sparse_min_wing_extent: float = 0.02
    bootstrap_samples: int = 64
    seed: int = 42


def _diag_id(parts: str) -> str:
    return f"arb-{hashlib.sha256(parts.encode('utf-8')).hexdigest()[:12]}"


def assess_sparse_expiry(
    surface_input: SurfaceInput,
    iv_points: List[IVPoint],
    settings: Optional[DiagnosticsSettings] = None,
    slice_index: int = 0,
) -> SparseExpiryDiagnostic:
    """Flag sparse expiries and quantify IV uncertainty via spread-perturbed bootstrap."""
    cfg = settings or DiagnosticsSettings()
    if not iv_points:
        return SparseExpiryDiagnostic(
            expiry_date=surface_input.expiry_date,
            time_to_expiry_years=surface_input.time_to_expiry_years,
            quote_count=0,
            min_recommended_quotes=cfg.sparse_min_quotes,
            k_min=0.0,
            k_max=0.0,
            k_span=0.0,
            max_k_gap=0.0,
            has_left_wing=False,
            has_right_wing=False,
            is_sparse=True,
            sparse_reasons=["no_valid_quotes"],
            uncertainty_level="high",
            median_iv_spread=0.0,
            bootstrap_iv_std_atm=None,
            bootstrap_iv_ci95_halfwidth_max=None,
            bootstrap_samples=0,
        )

    pts = sorted(iv_points, key=lambda p: p.log_moneyness)
    k_vals = np.asarray([p.log_moneyness for p in pts], dtype=float)
    iv_vals = np.asarray([p.implied_vol for p in pts], dtype=float)
    spreads = np.asarray([p.iv_spread for p in pts], dtype=float)

    k_min = float(k_vals[0])
    k_max = float(k_vals[-1])
    k_span = k_max - k_min
    gaps = np.diff(k_vals) if len(k_vals) > 1 else np.array([0.0])
    max_k_gap = float(np.max(gaps)) if len(gaps) > 0 else 0.0
    has_left_wing = k_min <= -cfg.sparse_min_wing_extent
    has_right_wing = k_max >= cfg.sparse_min_wing_extent
    median_spread = float(np.median(spreads))

    reasons: List[str] = []
    if len(pts) < cfg.sparse_min_quotes:
        reasons.append(f"low_quote_count ({len(pts)} < {cfg.sparse_min_quotes})")
    if k_span < cfg.sparse_min_k_span:
        reasons.append(f"narrow_strike_span ({k_span:.4f} < {cfg.sparse_min_k_span:.4f})")
    if max_k_gap > cfg.sparse_max_k_gap:
        reasons.append(f"large_strike_gap ({max_k_gap:.4f} > {cfg.sparse_max_k_gap:.4f})")
    if not has_left_wing:
        reasons.append(f"missing_put_wing (k_min={k_min:.4f} > -{cfg.sparse_min_wing_extent:.4f})")
    if not has_right_wing:
        reasons.append(f"missing_call_wing (k_max={k_max:.4f} < +{cfg.sparse_min_wing_extent:.4f})")

    is_sparse = len(reasons) > 0

    # Quantify uncertainty via deterministic spread-and-resampling bootstrap in IV space
    bootstrap_std_atm: Optional[float] = None
    bootstrap_ci95_max: Optional[float] = None
    used_samples = 0

    if len(pts) >= 3 and k_span > 1e-8:
        rng = np.random.default_rng(cfg.seed + slice_index * 7919)
        eval_grid = np.linspace(k_min, k_max, 21)
        samples: List[np.ndarray] = []
        # Half-spread acts as 1-sigma quote observation noise; sparse grids widen epistemic noise
        sparsity_factor = 1.0 + max(0.0, (cfg.sparse_min_quotes - len(pts)) * 0.25)
        sigma_obs = np.maximum(0.5 * spreads, 1e-4) * sparsity_factor

        for _ in range(cfg.bootstrap_samples):
            # Perturb quotes within bid-ask uncertainty and randomly jitter subset weights
            perturbed_iv = np.maximum(iv_vals + rng.normal(0.0, sigma_obs), 1e-4)
            # Deduplicate strictly increasing k for PCHIP evaluation
            uniq_k, uniq_idx = np.unique(k_vals, return_index=True)
            if len(uniq_k) < 3:
                break
            pchip = PchipInterpolator(uniq_k, perturbed_iv[uniq_idx], extrapolate=False)
            curve = np.asarray(pchip(eval_grid), dtype=float)
            if np.all(np.isfinite(curve)):
                samples.append(curve)

        if len(samples) >= 8:
            used_samples = len(samples)
            mat = np.vstack(samples)
            stds = np.std(mat, axis=0, ddof=1)
            atm_idx = int(np.argmin(np.abs(eval_grid)))
            bootstrap_std_atm = float(stds[atm_idx])
            bootstrap_ci95_max = float(1.96 * np.max(stds))

    if (
        is_sparse
        or median_spread > 0.03
        or (bootstrap_ci95_max is not None and bootstrap_ci95_max > 0.025)
    ):
        uncertainty_level = "high"
    elif median_spread > 0.01 or (bootstrap_ci95_max is not None and bootstrap_ci95_max > 0.008):
        uncertainty_level = "medium"
    else:
        uncertainty_level = "low"

    return SparseExpiryDiagnostic(
        expiry_date=surface_input.expiry_date,
        time_to_expiry_years=surface_input.time_to_expiry_years,
        quote_count=len(pts),
        min_recommended_quotes=cfg.sparse_min_quotes,
        k_min=k_min,
        k_max=k_max,
        k_span=k_span,
        max_k_gap=max_k_gap,
        has_left_wing=has_left_wing,
        has_right_wing=has_right_wing,
        is_sparse=is_sparse,
        sparse_reasons=reasons,
        uncertainty_level=uncertainty_level,
        median_iv_spread=median_spread,
        bootstrap_iv_std_atm=bootstrap_std_atm,
        bootstrap_iv_ci95_halfwidth_max=bootstrap_ci95_max,
        bootstrap_samples=used_samples,
    )


def diagnose_raw_quote_arbitrage(
    surface_inputs: Mapping[date, SurfaceInput],
    iv_points_by_expiry: Mapping[date, List[IVPoint]],
    settings: Optional[DiagnosticsSettings] = None,
) -> List[ArbitrageDiagnostic]:
    """Detect static arbitrage directly in market quotes BEFORE smile smoothing.

    Checks:
      1. Discrete call monotonicity & butterfly convexity across consecutive strikes.
      2. Cross-expiry calendar total-variance monotonicity on overlapping log-moneyness.
    """
    cfg = settings or DiagnosticsSettings()
    diagnostics: List[ArbitrageDiagnostic] = []
    ordered_expiries = sorted(
        surface_inputs.keys(), key=lambda d: surface_inputs[d].time_to_expiry_years
    )

    # 1. Per-expiry discrete call monotonicity and butterfly convexity
    for exp_date in ordered_expiries:
        pts = sorted(iv_points_by_expiry.get(exp_date, []), key=lambda p: float(p.strike))
        if len(pts) < 3:
            continue
        s_in = surface_inputs[exp_date]
        fwd = float(s_in.forward)
        df = s_in.discount_factor
        t_y = s_in.time_to_expiry_years

        # Convert every quote's solved IV into its equivalent Black-76 call price so OTM puts & calls
        # sit on a single consistent call-price curve C(K)
        strikes = [float(p.strike) for p in pts]
        call_prices = [
            float(black76_price(fwd, float(p.strike), t_y, p.implied_vol, df, "call")) for p in pts
        ]

        # Monotonicity: C(K_{i+1}) <= C(K_i)
        for i in range(len(pts) - 1):
            diff = call_prices[i + 1] - call_prices[i]
            if diff > abs(cfg.raw_butterfly_tol_inr):
                k_mid = pts[i + 1].log_moneyness
                diagnostics.append(
                    ArbitrageDiagnostic(
                        diagnostic_id=_diag_id(f"mono:{exp_date}:{pts[i + 1].strike}"),
                        stage="market_quotes",
                        kind=ArbitrageKind.RAW_QUOTE_MONOTONICITY,
                        severity="violation",
                        expiry_date=exp_date,
                        time_to_expiry_years=t_y,
                        strike=pts[i + 1].strike,
                        log_moneyness=k_mid,
                        magnitude=diff,
                        threshold=abs(cfg.raw_butterfly_tol_inr),
                        detail=(
                            f"Call-equivalent price increases with strike: C({pts[i + 1].strike}) - "
                            f"C({pts[i].strike}) = +{diff:.4f} INR on {exp_date.isoformat()}."
                        ),
                    )
                )

        # General non-uniform discrete butterfly convexity:
        # (C3 - C2)/(K3 - K2) - (C2 - C1)/(K2 - K1) >= 0
        for i in range(1, len(pts) - 1):
            k1, k2, k3 = strikes[i - 1], strikes[i], strikes[i + 1]
            if k2 <= k1 or k3 <= k2:
                continue
            c1, c2, c3 = call_prices[i - 1], call_prices[i], call_prices[i + 1]
            slope_left = (c2 - c1) / (k2 - k1)
            slope_right = (c3 - c2) / (k3 - k2)
            butterfly_slope_diff = slope_right - slope_left
            if butterfly_slope_diff < cfg.raw_butterfly_tol_inr:
                diagnostics.append(
                    ArbitrageDiagnostic(
                        diagnostic_id=_diag_id(f"rawbf:{exp_date}:{pts[i].strike}"),
                        stage="market_quotes",
                        kind=ArbitrageKind.RAW_QUOTE_BUTTERFLY,
                        severity="violation",
                        expiry_date=exp_date,
                        time_to_expiry_years=t_y,
                        strike=pts[i].strike,
                        log_moneyness=pts[i].log_moneyness,
                        magnitude=butterfly_slope_diff,
                        threshold=cfg.raw_butterfly_tol_inr,
                        detail=(
                            f"Raw quote butterfly violation around K={pts[i].strike} on "
                            f"{exp_date.isoformat()}: call slope diff={butterfly_slope_diff:.6f} "
                            f"< {cfg.raw_butterfly_tol_inr:.6f}."
                        ),
                    )
                )

    # 2. Cross-expiry raw-quote calendar variance checks on overlapping log-moneyness
    for idx in range(len(ordered_expiries) - 1):
        d0 = ordered_expiries[idx]
        d1 = ordered_expiries[idx + 1]
        pts0 = sorted(iv_points_by_expiry.get(d0, []), key=lambda p: p.log_moneyness)
        pts1 = sorted(iv_points_by_expiry.get(d1, []), key=lambda p: p.log_moneyness)
        if len(pts0) < 2 or len(pts1) < 2:
            continue
        k_arr0 = np.asarray([p.log_moneyness for p in pts0], dtype=float)
        w0 = np.asarray([p.total_variance for p in pts0], dtype=float)
        k_arr1 = np.asarray([p.log_moneyness for p in pts1], dtype=float)
        w1 = np.asarray([p.total_variance for p in pts1], dtype=float)

        k_lo = max(float(k_arr0[0]), float(k_arr1[0]))
        k_hi = min(float(k_arr0[-1]), float(k_arr1[-1]))
        if k_hi <= k_lo:
            continue

        # Evaluate at every observed k in the overlap using piecewise-linear interpolation on raw points
        overlap_k = np.unique(
            np.concatenate(
                [
                    k_arr0[(k_arr0 >= k_lo) & (k_arr0 <= k_hi)],
                    k_arr1[(k_arr1 >= k_lo) & (k_arr1 <= k_hi)],
                ]
            )
        )
        if len(overlap_k) == 0:
            continue
        w0_interp = np.interp(overlap_k, k_arr0, w0)
        w1_interp = np.interp(overlap_k, k_arr1, w1)
        cal_diff = w1_interp - w0_interp
        bad_idx = np.where(cal_diff < cfg.raw_calendar_variance_tol)[0]
        if len(bad_idx) > 0:
            worst = int(bad_idx[int(np.argmin(cal_diff[bad_idx]))])
            k_bad = float(overlap_k[worst])
            s1 = surface_inputs[d1]
            strike_est = Decimal(f"{float(s1.forward) * math.exp(k_bad):.2f}")
            diagnostics.append(
                ArbitrageDiagnostic(
                    diagnostic_id=_diag_id(f"rawcal:{d0}:{d1}:{k_bad:.4f}"),
                    stage="market_quotes",
                    kind=ArbitrageKind.RAW_QUOTE_CALENDAR,
                    severity="violation",
                    expiry_date=d1,
                    time_to_expiry_years=s1.time_to_expiry_years,
                    strike=strike_est,
                    log_moneyness=k_bad,
                    magnitude=float(cal_diff[worst]),
                    threshold=cfg.raw_calendar_variance_tol,
                    detail=(
                        f"Raw quote calendar total-variance inversion between {d0.isoformat()} and "
                        f"{d1.isoformat()}: w(T2) - w(T1) = {cal_diff[worst]:.6e} < "
                        f"{cfg.raw_calendar_variance_tol:.6e} at k={k_bad:.4f} "
                        f"({len(bad_idx)} overlapping points violated)."
                    ),
                )
            )

    return diagnostics


def diagnose_fitted_surface_arbitrage(
    fits: List[SurfaceFit],
    settings: Optional[DiagnosticsSettings] = None,
) -> Tuple[List[ArbitrageDiagnostic], Optional[float], Optional[float], Optional[float]]:
    """Diagnose butterfly (Durrleman + call convexity) and calendar arbitrage on fitted slices.

    When all slices are SVI, delegates directly to the pinned
    `volatility_surface_engine.arbitrage.check_surface_arbitrage` core engine.
    When any slice uses PCHIP fallback, runs the identical Durrleman, call-convexity,
    and calendar total-variance checks across the mixed slices.
    """
    cfg = settings or DiagnosticsSettings()
    if not fits:
        return [], None, None, None

    ordered = sorted(fits, key=lambda f: f.time_to_expiry_years)
    diagnostics: List[ArbitrageDiagnostic] = []

    if all(f.model == SmileModel.SVI for f in ordered):
        vse_slices = [
            SliceCalibrationResult(
                expiry_timestamp=f.expiry_date.isoformat(),
                time_to_expiry_years=f.time_to_expiry_years,
                forward=float(f.forward),
                discount_factor=f.discount_factor,
                k_min=f.k_min,
                k_max=f.k_max,
                quote_count=f.quote_count,
                svi_params=SVIParameters(
                    a=float(f.params["a"]),
                    b=float(f.params["b"]),
                    rho=float(f.params["rho"]),
                    m=float(f.params["m"]),
                    sigma=float(f.params["sigma"]),
                ),
                sabr_params=None,
                svi_weighted_rmse_iv=f.weighted_rmse_iv,
                svi_unweighted_rmse_iv=f.unweighted_rmse_iv,
                svi_max_abs_err_iv=f.max_abs_err_iv,
                sabr_weighted_rmse_iv=None,
                sabr_unweighted_rmse_iv=None,
                sabr_max_abs_err_iv=None,
                svi_converged=f.converged,
                sabr_converged=False,
                svi_nfev=f.nfev,
                sabr_nfev=0,
            )
            for f in ordered
        ]
        arb_cfg = ArbitrageConfig(
            k_grid_points=cfg.k_grid_points,
            t_grid_points=cfg.t_grid_points,
            butterfly_density_tol=cfg.butterfly_density_tol,
            butterfly_call_convexity_tol=cfg.butterfly_call_convexity_tol,
            calendar_variance_tol=cfg.calendar_variance_tol,
            reject_on_violation=False,
        )
        res = check_surface_arbitrage(vse_slices, arb_cfg)
        for idx, v in enumerate(res.violations):
            exp_d = date.fromisoformat(v.expiry_timestamp) if v.expiry_timestamp else None
            strike_d = None if v.strike is None else Decimal(f"{v.strike:.2f}")
            diagnostics.append(
                ArbitrageDiagnostic(
                    diagnostic_id=_diag_id(f"fit:{idx}:{v.kind}:{v.time_to_expiry_years}:{v.k}"),
                    stage="fitted_surface",
                    kind=ArbitrageKind(v.kind),
                    severity="violation",
                    expiry_date=exp_d,
                    time_to_expiry_years=v.time_to_expiry_years,
                    strike=strike_d,
                    log_moneyness=v.k,
                    magnitude=v.magnitude,
                    threshold=v.threshold,
                    detail=v.detail,
                )
            )
        return (
            diagnostics,
            res.min_butterfly_density,
            res.min_call_convexity,
            res.min_calendar_variance_diff,
        )

    # Mixed SVI + PCHIP path: same Durrleman, call-convexity, and calendar total-variance checks
    min_density = float("inf")
    min_convexity = float("inf")
    min_cal_diff = float("inf")

    for sl in ordered:
        if sl.k_max <= sl.k_min:
            continue
        k_grid = np.linspace(sl.k_min, sl.k_max, cfg.k_grid_points)
        w, _, _ = evaluate_smile_total_variance(k_grid, sl)
        g_vals = evaluate_smile_durrleman(k_grid, sl)
        eff_g = np.where(w <= 0.0, -np.abs(w) - 1.0, g_vals)
        min_density = min(min_density, float(np.min(eff_g)))
        bad_g = np.where(eff_g < cfg.butterfly_density_tol)[0]
        if len(bad_g) > 0:
            worst = int(bad_g[int(np.argmin(eff_g[bad_g]))])
            k_bad = float(k_grid[worst])
            diagnostics.append(
                ArbitrageDiagnostic(
                    diagnostic_id=_diag_id(f"mixg:{sl.expiry_date}:{k_bad:.4f}"),
                    stage="fitted_surface",
                    kind=ArbitrageKind.BUTTERFLY_DENSITY,
                    severity="violation",
                    expiry_date=sl.expiry_date,
                    time_to_expiry_years=sl.time_to_expiry_years,
                    strike=Decimal(f"{float(sl.forward) * math.exp(k_bad):.2f}"),
                    log_moneyness=k_bad,
                    magnitude=float(eff_g[worst]),
                    threshold=cfg.butterfly_density_tol,
                    detail=(
                        f"Durrleman density g(k)={eff_g[worst]:.6e} < {cfg.butterfly_density_tol:.6e} "
                        f"on {sl.expiry_date.isoformat()} at k={k_bad:.4f}."
                    ),
                )
            )

        fwd = float(sl.forward)
        strikes = np.linspace(fwd * math.exp(sl.k_min), fwd * math.exp(sl.k_max), cfg.k_grid_points)
        dk = float(strikes[1] - strikes[0])
        k_s = np.log(strikes / fwd)
        w_s, _, _ = evaluate_smile_total_variance(k_s, sl)
        vols = np.sqrt(np.maximum(w_s, 1e-16) / sl.time_to_expiry_years)
        calls = np.array(
            [
                black76_price(
                    fwd, float(K), sl.time_to_expiry_years, float(v), sl.discount_factor, "call"
                )
                for K, v in zip(strikes, vols)
            ],
            dtype=float,
        )
        second_diff = (calls[:-2] - 2.0 * calls[1:-1] + calls[2:]) / (dk * dk)
        norm_conv = (fwd / sl.discount_factor) * second_diff
        min_convexity = min(min_convexity, float(np.min(norm_conv)))
        bad_c = np.where(norm_conv < cfg.butterfly_call_convexity_tol)[0]
        if len(bad_c) > 0:
            worst = int(bad_c[int(np.argmin(norm_conv[bad_c]))])
            k_strike = float(strikes[worst + 1])
            diagnostics.append(
                ArbitrageDiagnostic(
                    diagnostic_id=_diag_id(f"mixc:{sl.expiry_date}:{k_strike:.2f}"),
                    stage="fitted_surface",
                    kind=ArbitrageKind.BUTTERFLY_CALL_CONVEXITY,
                    severity="violation",
                    expiry_date=sl.expiry_date,
                    time_to_expiry_years=sl.time_to_expiry_years,
                    strike=Decimal(f"{k_strike:.2f}"),
                    log_moneyness=math.log(k_strike / fwd),
                    magnitude=float(norm_conv[worst]),
                    threshold=cfg.butterfly_call_convexity_tol,
                    detail=(
                        f"Call butterfly convexity {norm_conv[worst]:.6e} < "
                        f"{cfg.butterfly_call_convexity_tol:.6e} on {sl.expiry_date.isoformat()}."
                    ),
                )
            )

    if len(ordered) >= 2:
        for i in range(len(ordered) - 1):
            s0, s1 = ordered[i], ordered[i + 1]
            k_lo = max(s0.k_min, s1.k_min)
            k_hi = min(s0.k_max, s1.k_max)
            if k_hi <= k_lo:
                continue
            k_grid = np.linspace(k_lo, k_hi, cfg.k_grid_points)
            w0, _, _ = evaluate_smile_total_variance(k_grid, s0)
            w1, _, _ = evaluate_smile_total_variance(k_grid, s1)
            diff = w1 - w0
            min_cal_diff = min(min_cal_diff, float(np.min(diff)))
            bad_cal = np.where(diff < cfg.calendar_variance_tol)[0]
            if len(bad_cal) > 0:
                worst = int(bad_cal[int(np.argmin(diff[bad_cal]))])
                k_bad = float(k_grid[worst])
                diagnostics.append(
                    ArbitrageDiagnostic(
                        diagnostic_id=_diag_id(
                            f"mixcal:{s0.expiry_date}:{s1.expiry_date}:{k_bad:.4f}"
                        ),
                        stage="fitted_surface",
                        kind=ArbitrageKind.CALENDAR_VARIANCE,
                        severity="violation",
                        expiry_date=s1.expiry_date,
                        time_to_expiry_years=s1.time_to_expiry_years,
                        strike=Decimal(f"{float(s1.forward) * math.exp(k_bad):.2f}"),
                        log_moneyness=k_bad,
                        magnitude=float(diff[worst]),
                        threshold=cfg.calendar_variance_tol,
                        detail=(
                            f"Calendar total-variance decrease {diff[worst]:.6e} < "
                            f"{cfg.calendar_variance_tol:.6e} between {s0.expiry_date.isoformat()} "
                            f"and {s1.expiry_date.isoformat()} at k={k_bad:.4f}."
                        ),
                    )
                )
    else:
        min_cal_diff = 0.0

    return (
        diagnostics,
        None if not math.isfinite(min_density) else min_density,
        None if not math.isfinite(min_convexity) else min_convexity,
        None if not math.isfinite(min_cal_diff) else min_cal_diff,
    )
