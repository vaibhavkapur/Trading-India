"""M3: Per-expiry smile fitting using constrained SVI (reused core) and robust PCHIP fallback."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.interpolate import PchipInterpolator
from volatility_surface_engine.models import CalibrationError, SVIConfig, SVIParameters
from volatility_surface_engine.svi import (
    durrleman_density,
    fit_svi_slice,
    svi_derivatives,
    svi_implied_vol,
    svi_total_variance,
)

from india_vol_surface.domain.contracts import (
    IVPoint,
    SmileModel,
    SparseExpiryDiagnostic,
    SurfaceFit,
    SurfaceInput,
)
from india_vol_surface.errors import CalibrationFailedError


@dataclass(frozen=True)
class SmileFitSettings:
    """Configuration for per-expiry smile calibration."""

    preferred_model: SmileModel = SmileModel.SVI
    min_svi_quotes: int = 5
    min_pchip_quotes: int = 3
    svi_num_restarts: int = 8
    svi_max_nfev: int = 1500
    svi_butterfly_penalty_weight: float = 500.0
    seed: int = 42


def evaluate_smile_total_variance(
    k: np.ndarray,
    fit: SurfaceFit,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate total implied variance and analytic/numeric derivatives (w, w', w'') for a fit."""
    k_arr = np.asarray(k, dtype=float)
    if fit.model == SmileModel.SVI:
        p = SVIParameters(
            a=float(fit.params["a"]),
            b=float(fit.params["b"]),
            rho=float(fit.params["rho"]),
            m=float(fit.params["m"]),
            sigma=float(fit.params["sigma"]),
        )
        return svi_derivatives(k_arr, p)

    # PCHIP total-variance interpolator stored via knot coordinates
    k_knots = np.asarray(fit.params["k_knots"], dtype=float)
    w_knots = np.asarray(fit.params["w_knots"], dtype=float)
    interp = PchipInterpolator(k_knots, w_knots, extrapolate=True)
    w = np.asarray(interp(k_arr), dtype=float)
    dw = np.asarray(interp.derivative(1)(k_arr), dtype=float)
    d2w = np.asarray(interp.derivative(2)(k_arr), dtype=float)
    return w, dw, d2w


def evaluate_smile_iv(k: np.ndarray, fit: SurfaceFit) -> np.ndarray:
    """Evaluate annualized implied volatility sqrt(w(k) / T) for a calibrated slice."""
    w, _, _ = evaluate_smile_total_variance(k, fit)
    return np.sqrt(np.maximum(w, 1e-16) / fit.time_to_expiry_years)


def evaluate_smile_durrleman(k: np.ndarray, fit: SurfaceFit) -> np.ndarray:
    """Evaluate Durrleman local density g(k) for a calibrated slice."""
    w, dw, d2w = evaluate_smile_total_variance(k, fit)
    return np.asarray(durrleman_density(w, dw, d2w, np.asarray(k, dtype=float)), dtype=float)


def _fit_pchip_slice(
    k_vals: np.ndarray,
    iv_vals: np.ndarray,
    weights: np.ndarray,
    time_to_expiry: float,
) -> Tuple[Dict[str, Any], float, float, float]:
    """Fit a shape-preserving PCHIP curve in total variance space on unique sorted strikes."""
    order = np.argsort(k_vals)
    k_sorted = k_vals[order]
    iv_sorted = iv_vals[order]
    w_sorted = weights[order]

    # Deduplicate identical log-moneyness points by weighted average
    unique_k: List[float] = []
    unique_w_var: List[float] = []
    i = 0
    while i < len(k_sorted):
        j = i + 1
        while j < len(k_sorted) and abs(k_sorted[j] - k_sorted[i]) <= 1e-10:
            j += 1
        seg_w = w_sorted[i:j]
        seg_tv = (iv_sorted[i:j] ** 2) * time_to_expiry
        unique_k.append(float(np.mean(k_sorted[i:j])))
        unique_w_var.append(float(np.sum(seg_w * seg_tv) / np.sum(seg_w)))
        i = j

    if len(unique_k) < 3:
        raise CalibrationFailedError(
            f"PCHIP smile requires at least 3 distinct strikes, got {len(unique_k)}."
        )

    k_knots = np.asarray(unique_k, dtype=float)
    w_knots = np.maximum(np.asarray(unique_w_var, dtype=float), 1e-12)
    interp = PchipInterpolator(k_knots, w_knots, extrapolate=True)
    w_pred = np.maximum(np.asarray(interp(k_vals), dtype=float), 1e-12)
    iv_pred = np.sqrt(w_pred / time_to_expiry)

    norm_w = weights / np.sum(weights)
    errors = iv_pred - iv_vals
    w_rmse = float(np.sqrt(np.sum(norm_w * (errors**2))))
    u_rmse = float(np.sqrt(np.mean(errors**2)))
    max_err = float(np.max(np.abs(errors)))
    params: Dict[str, Any] = {
        "k_knots": [round(float(x), 10) for x in k_knots],
        "w_knots": [round(float(x), 12) for x in w_knots],
    }
    return params, w_rmse, u_rmse, max_err


def fit_expiry_smile(
    surface_input: SurfaceInput,
    iv_points: List[IVPoint],
    uncertainty: SparseExpiryDiagnostic,
    settings: Optional[SmileFitSettings] = None,
    slice_index: int = 0,
) -> SurfaceFit:
    """Fit a single expiry slice with constrained SVI or robust PCHIP fallback."""
    cfg = settings or SmileFitSettings()
    if len(iv_points) < cfg.min_pchip_quotes:
        raise CalibrationFailedError(
            f"Expiry {surface_input.expiry_date.isoformat()} has only {len(iv_points)} valid "
            f"IV points; minimum required is {cfg.min_pchip_quotes}.",
            details={
                "expiry_date": surface_input.expiry_date.isoformat(),
                "quote_count": len(iv_points),
                "min_required": cfg.min_pchip_quotes,
            },
        )

    k_vals = np.asarray([pt.log_moneyness for pt in iv_points], dtype=float)
    iv_vals = np.asarray([pt.implied_vol for pt in iv_points], dtype=float)
    weights = np.asarray([pt.weight for pt in iv_points], dtype=float)
    t_y = surface_input.time_to_expiry_years
    k_min = float(np.min(k_vals))
    k_max = float(np.max(k_vals))

    chosen_model = cfg.preferred_model
    fallback_note: Optional[str] = None

    if chosen_model == SmileModel.SVI and len(iv_points) < cfg.min_svi_quotes:
        chosen_model = SmileModel.PCHIP
        fallback_note = (
            f"Fallback from SVI to PCHIP: only {len(iv_points)} quotes available "
            f"(SVI minimum is {cfg.min_svi_quotes})."
        )

    if chosen_model == SmileModel.SVI:
        svi_cfg = SVIConfig(
            num_restarts=cfg.svi_num_restarts,
            max_nfev=cfg.svi_max_nfev,
            butterfly_penalty_weight=cfg.svi_butterfly_penalty_weight,
            min_slice_quotes=cfg.min_svi_quotes,
        )
        try:
            params_obj, w_rmse, u_rmse, max_err, converged, nfev = fit_svi_slice(
                k_vals=k_vals,
                iv_vals=iv_vals,
                weights=weights,
                time_to_expiry=t_y,
                config=svi_cfg,
                seed=cfg.seed + slice_index * 101,
            )
            params_dict: Dict[str, Any] = {
                "a": params_obj.a,
                "b": params_obj.b,
                "rho": params_obj.rho,
                "m": params_obj.m,
                "sigma": params_obj.sigma,
            }
            # Verify positivity over fitted domain
            w_check = svi_total_variance(k_vals, params_obj)
            if float(np.min(w_check)) <= 0.0:
                raise CalibrationError("Fitted SVI produced non-positive total variance.")
        except CalibrationError as exc:
            chosen_model = SmileModel.PCHIP
            params_dict, w_rmse, u_rmse, max_err = _fit_pchip_slice(k_vals, iv_vals, weights, t_y)
            converged = True
            nfev = 1
            fallback_note = f"Fallback from SVI to PCHIP after SVI error: {exc.message}"
    else:
        params_dict, w_rmse, u_rmse, max_err = _fit_pchip_slice(k_vals, iv_vals, weights, t_y)
        converged = True
        nfev = 1

    fit_hash = hashlib.sha256(
        f"{surface_input.surface_input_id}:{chosen_model.value}:{len(iv_points)}".encode()
    ).hexdigest()[:12]

    return SurfaceFit(
        fit_id=f"fit-{fit_hash}",
        expiry_date=surface_input.expiry_date,
        time_to_expiry_years=t_y,
        forward=surface_input.forward,
        discount_factor=surface_input.discount_factor,
        model=chosen_model,
        params=params_dict,
        k_min=k_min,
        k_max=k_max,
        quote_count=len(iv_points),
        weighted_rmse_iv=w_rmse,
        unweighted_rmse_iv=u_rmse,
        max_abs_err_iv=max_err,
        converged=converged,
        nfev=nfev,
        is_sparse=uncertainty.is_sparse,
        uncertainty=uncertainty,
        iv_points=list(iv_points),
        fallback_note=fallback_note,
    )


__all__ = [
    "SmileFitSettings",
    "evaluate_smile_durrleman",
    "evaluate_smile_iv",
    "evaluate_smile_total_variance",
    "fit_expiry_smile",
    "svi_implied_vol",
]
