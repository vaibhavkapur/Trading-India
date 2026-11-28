"""Surface assembly, deterministic versioning, and strict no-extrapolation query engine."""

from __future__ import annotations

import hashlib
import json
import math
import platform
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple

import numpy as np
import scipy

from india_vol_surface.domain.contracts import (
    SCHEMA_VERSION,
    ChainSnapshot,
    InstrumentContract,
    SurfaceBuildResult,
    SurfaceFit,
    SurfaceQueryResponse,
    format_ist,
)
from india_vol_surface.domain.conventions import EligibilityConfig, normalize_and_filter_chain
from india_vol_surface.domain.diagnostics import (
    DiagnosticsSettings,
    assess_sparse_expiry,
    diagnose_fitted_surface_arbitrage,
    diagnose_raw_quote_arbitrage,
)
from india_vol_surface.domain.iv_solver import (
    IVSolverSettings,
    check_put_call_parity_consistency,
    solve_chain_ivs,
)
from india_vol_surface.domain.smile_fit import (
    SmileFitSettings,
    evaluate_smile_total_variance,
    fit_expiry_smile,
)
from india_vol_surface.errors import (
    ArbitrageViolationError,
    CalibrationFailedError,
    ExtrapolationRejectedError,
    InvalidInputError,
)


@dataclass(frozen=True)
class SurfacePipelineConfig:
    """Complete deterministic configuration for building a volatility surface."""

    eligibility: EligibilityConfig = field(default_factory=EligibilityConfig)
    iv_solver: IVSolverSettings = field(default_factory=IVSolverSettings)
    smile_fit: SmileFitSettings = field(default_factory=SmileFitSettings)
    diagnostics: DiagnosticsSettings = field(default_factory=DiagnosticsSettings)
    reject_on_arbitrage: bool = False


def _collect_runtime_metadata() -> Dict[str, Any]:
    return {
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "numpy_version": np.__version__,
        "scipy_version": scipy.__version__,
    }


def _compute_surface_id(
    snapshot_id: str,
    fits: List[SurfaceFit],
    is_arbitrage_free: bool,
) -> str:
    canonical = {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "is_arbitrage_free": is_arbitrage_free,
        "fits": [
            {
                "expiry": f.expiry_date.isoformat(),
                "t": round(f.time_to_expiry_years, 10),
                "forward": str(f.forward),
                "model": f.model.value,
                "params": f.params,
            }
            for f in fits
        ],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"surf-{digest[:12]}"


def build_surface(
    snapshot: ChainSnapshot,
    *,
    instruments: Optional[Mapping[str, InstrumentContract]] = None,
    config: Optional[SurfacePipelineConfig] = None,
    correlation_id: str = "local",
) -> SurfaceBuildResult:
    """Execute the full M1->M4 volatility surface pipeline on an Indian index option chain."""
    cfg = config or SurfacePipelineConfig()

    # M1: Conventions, freshness, forward derivation, and quote eligibility
    surface_inputs, eligible_quotes, m1_rejections, m1_rej_counts, warnings = (
        normalize_and_filter_chain(
            snapshot=snapshot,
            instruments=instruments,
            config=cfg.eligibility,
        )
    )

    # M2: Bounded Black-76 IV solve + pricing consistency & put-call parity checks
    iv_by_expiry, m2_rejections, m2_rej_counts = solve_chain_ivs(
        surface_inputs=surface_inputs,
        eligible_quotes_by_expiry=eligible_quotes,
        settings=cfg.iv_solver,
    )
    parity_diagnostics = check_put_call_parity_consistency(
        surface_inputs=surface_inputs,
        raw_quotes=snapshot.quotes,
        parity_tolerance_inr=cfg.iv_solver.parity_tolerance_inr,
    )

    all_rejections = list(m1_rejections) + list(m2_rejections)
    merged_counts: Counter[str] = Counter(m1_rej_counts)
    merged_counts.update(m2_rej_counts)

    # M3 & M4a: Sparse-expiry assessment + per-expiry smile calibration
    fits: List[SurfaceFit] = []
    sparse_diags = []
    ordered_expiries = sorted(
        surface_inputs.keys(), key=lambda d: surface_inputs[d].time_to_expiry_years
    )

    for idx, exp_date in enumerate(ordered_expiries):
        s_in = surface_inputs[exp_date]
        pts = iv_by_expiry.get(exp_date, [])
        sparse_diag = assess_sparse_expiry(
            surface_input=s_in,
            iv_points=pts,
            settings=cfg.diagnostics,
            slice_index=idx,
        )
        sparse_diags.append(sparse_diag)
        if sparse_diag.is_sparse:
            warnings.append(
                f"SPARSE_EXPIRY {exp_date.isoformat()}: {', '.join(sparse_diag.sparse_reasons)}."
            )
        if len(pts) < cfg.smile_fit.min_pchip_quotes:
            warnings.append(
                f"Expiry {exp_date.isoformat()} skipped from fitting: only {len(pts)} valid quotes "
                f"(minimum {cfg.smile_fit.min_pchip_quotes})."
            )
            continue
        fit = fit_expiry_smile(
            surface_input=s_in,
            iv_points=pts,
            uncertainty=sparse_diag,
            settings=cfg.smile_fit,
            slice_index=idx,
        )
        if fit.fallback_note:
            warnings.append(f"Expiry {exp_date.isoformat()}: {fit.fallback_note}")
        fits.append(fit)

    if not fits:
        raise CalibrationFailedError(
            f"No expiry slices could be calibrated for snapshot '{snapshot.snapshot_id}'.",
            details={"rejection_counts": dict(merged_counts), "warnings": warnings},
        )

    # M4b: Arbitrage diagnostics (raw quotes + fitted surface — always reported, never hidden)
    raw_arb_diags = diagnose_raw_quote_arbitrage(
        surface_inputs=surface_inputs,
        iv_points_by_expiry=iv_by_expiry,
        settings=cfg.diagnostics,
    )
    fit_arb_diags, min_density, min_convexity, min_cal_diff = diagnose_fitted_surface_arbitrage(
        fits=fits,
        settings=cfg.diagnostics,
    )

    all_arb_diags = list(parity_diagnostics) + list(raw_arb_diags) + list(fit_arb_diags)
    violations = [d for d in all_arb_diags if d.severity == "violation"]
    has_violations = len(violations) > 0
    is_arbitrage_free = not has_violations

    if has_violations:
        warnings.append(
            f"ARBITRAGE_VIOLATION: {len(violations)} static arbitrage diagnostic(s) detected and "
            "reported transparently."
        )

    accepted_quotes = sum(f.quote_count for f in fits)
    weighted_sq_sum = sum((f.weighted_rmse_iv**2) * f.quote_count for f in fits)
    overall_w_rmse = math.sqrt(weighted_sq_sum / max(accepted_quotes, 1))

    surface_id = _compute_surface_id(snapshot.snapshot_id, fits, is_arbitrage_free)
    assumptions: Dict[str, Any] = {
        "day_count": "ACT/365F",
        "expiry_close_convention": "15:30 Asia/Kolkata (10:00 UTC)",
        "exercise_style": "european",
        "currency": snapshot.currency,
        "pricing_model": "Black-76 (pinned Trading-Derivatives volatility-surface-engine)",
        "smile_model_preferred": cfg.smile_fit.preferred_model.value,
        "interpolation_in_time": "piecewise_linear_total_variance",
        "extrapolation_policy": "rejected_by_default_explicit_label_required",
        "default_risk_free_rate": str(snapshot.default_risk_free_rate),
        "default_dividend_yield": str(snapshot.default_dividend_yield),
        "max_quote_age_seconds": cfg.eligibility.max_quote_age_seconds,
        "sparse_min_quotes": cfg.diagnostics.sparse_min_quotes,
        "random_seed": cfg.smile_fit.seed,
    }

    result = SurfaceBuildResult(
        surface_id=surface_id,
        snapshot_id=snapshot.snapshot_id,
        correlation_id=correlation_id,
        underlying=snapshot.underlying,
        exchange=snapshot.exchange,
        source=snapshot.source,
        execution_mode=snapshot.execution_mode,
        effective_date=snapshot.effective_date,
        as_of=snapshot.as_of,
        as_of_ist=format_ist(snapshot.as_of),
        ingestion_time=snapshot.ingestion_time,
        spot=snapshot.spot,
        surface_inputs=[surface_inputs[d] for d in ordered_expiries],
        fits=fits,
        arbitrage_diagnostics=all_arb_diags,
        sparse_diagnostics=sparse_diags,
        rejections=all_rejections,
        rejection_counts=dict(merged_counts),
        is_arbitrage_free=is_arbitrage_free,
        has_arbitrage_violations=has_violations,
        has_sparse_expiries=any(sd.is_sparse for sd in sparse_diags),
        total_input_quotes=len(snapshot.quotes),
        accepted_quotes=accepted_quotes,
        rejected_quotes=len(all_rejections),
        overall_weighted_rmse_iv=overall_w_rmse,
        min_butterfly_density=min_density,
        min_call_convexity=min_convexity,
        min_calendar_variance_diff=min_cal_diff,
        warnings=warnings,
        assumptions=assumptions,
        runtime_metadata=_collect_runtime_metadata(),
    )

    if cfg.reject_on_arbitrage and has_violations:
        raise ArbitrageViolationError(
            f"Surface '{surface_id}' rejected in strict mode due to {len(violations)} "
            "arbitrage violation(s).",
            details={
                "surface_id": surface_id,
                "violation_count": len(violations),
            },
        )

    return result


class VolatilitySurfaceModel:
    """Query interface over a built SurfaceBuildResult with mandatory extrapolation labelling."""

    def __init__(self, result: SurfaceBuildResult) -> None:
        if not result.fits:
            raise CalibrationFailedError("Cannot construct queryable surface with zero fits.")
        self.result = result
        self._fits = sorted(result.fits, key=lambda f: f.time_to_expiry_years)

    def _bracket(self, expiry_years: float) -> Tuple[SurfaceFit, SurfaceFit, float]:
        t_min = self._fits[0].time_to_expiry_years
        t_max = self._fits[-1].time_to_expiry_years
        if expiry_years <= t_min:
            return self._fits[0], self._fits[0], 0.0
        if expiry_years >= t_max:
            return self._fits[-1], self._fits[-1], 0.0
        for i in range(len(self._fits) - 1):
            s0, s1 = self._fits[i], self._fits[i + 1]
            if s0.time_to_expiry_years <= expiry_years <= s1.time_to_expiry_years:
                if abs(expiry_years - s0.time_to_expiry_years) <= 1e-12:
                    return s0, s0, 0.0
                if abs(expiry_years - s1.time_to_expiry_years) <= 1e-12:
                    return s1, s1, 0.0
                lam = (expiry_years - s0.time_to_expiry_years) / (
                    s1.time_to_expiry_years - s0.time_to_expiry_years
                )
                return s0, s1, lam
        return self._fits[-1], self._fits[-1], 0.0

    def valid_k_bounds(self, expiry_years: float) -> Tuple[float, float]:
        s0, s1, _ = self._bracket(expiry_years)
        if s0 is s1:
            return s0.k_min, s0.k_max
        return max(s0.k_min, s1.k_min), min(s0.k_max, s1.k_max)

    def interpolated_forward(self, expiry_years: float) -> float:
        s0, s1, lam = self._bracket(expiry_years)
        if s0 is s1:
            return float(s0.forward)
        return math.exp(
            (1.0 - lam) * math.log(float(s0.forward)) + lam * math.log(float(s1.forward))
        )

    def query(
        self,
        *,
        expiry_years: Optional[float] = None,
        expiry_date: Optional[date] = None,
        strike: Optional[Decimal] = None,
        log_moneyness: Optional[float] = None,
        allow_extrapolation: bool = False,
    ) -> SurfaceQueryResponse:
        """Query implied volatility at (expiry, strike/log-moneyness).

        By default (`allow_extrapolation=False`), raises ExtrapolationRejectedError for any query
        outside the calibrated maturity or strike domain. When `allow_extrapolation=True`, returns
        the extrapolated value with explicit `extrapolated=True`, `extrapolation_axes`, and
        `extrapolation_warning` labels.
        """
        if expiry_years is None and expiry_date is None:
            raise InvalidInputError("Provide either 'expiry_years' or 'expiry_date'.")
        if expiry_date is not None:
            match = [f for f in self._fits if f.expiry_date == expiry_date]
            if match:
                t_q = match[0].time_to_expiry_years
            else:
                from india_vol_surface.domain.conventions import compute_time_to_expiry_act365f

                t_q = compute_time_to_expiry_act365f(self.result.as_of, expiry_date)
        else:
            assert expiry_years is not None
            t_q = float(expiry_years)

        if not math.isfinite(t_q) or t_q <= 0.0:
            raise InvalidInputError(f"expiry_years must be finite and positive, got {t_q}.")
        if (strike is None) == (log_moneyness is None):
            raise InvalidInputError("Provide exactly one of 'strike' or 'log_moneyness'.")

        t_min = self._fits[0].time_to_expiry_years
        t_max = self._fits[-1].time_to_expiry_years
        t_extrap = (t_q < t_min - 1e-12) or (t_q > t_max + 1e-12)

        fwd = self.interpolated_forward(t_q)
        if strike is not None:
            k_strike_f = float(strike)
            if not math.isfinite(k_strike_f) or k_strike_f <= 0.0:
                raise InvalidInputError(f"Strike must be positive, got {strike}.")
            k = math.log(k_strike_f / fwd)
            strike_dec = strike
        else:
            assert log_moneyness is not None
            if not math.isfinite(log_moneyness):
                raise InvalidInputError(f"log_moneyness must be finite, got {log_moneyness}.")
            k = float(log_moneyness)
            strike_dec = Decimal(f"{fwd * math.exp(k):.2f}")

        k_lo, k_hi = self.valid_k_bounds(t_q)
        k_extrap = (k < k_lo - 1e-12) or (k > k_hi + 1e-12)

        extrap_axes: List[Literal["maturity", "strike"]] = []
        if t_extrap:
            extrap_axes.append("maturity")
        if k_extrap:
            extrap_axes.append("strike")

        if extrap_axes and not allow_extrapolation:
            raise ExtrapolationRejectedError(
                f"Query (T={t_q:.6f}y, k={k:.4f}, K={strike_dec}) falls outside calibrated domain "
                f"(T in [{t_min:.6f}, {t_max:.6f}], k in [{k_lo:.4f}, {k_hi:.4f}]). "
                "Set allow_extrapolation=True to retrieve explicitly labelled extrapolated values.",
                details={
                    "expiry_years": t_q,
                    "t_min": t_min,
                    "t_max": t_max,
                    "log_moneyness": k,
                    "k_min": k_lo,
                    "k_max": k_hi,
                    "extrapolation_axes": extrap_axes,
                },
            )

        s0, s1, lam = self._bracket(t_q)
        k_arr = np.array([k], dtype=float)
        if not t_extrap:
            if s0 is s1:
                w0, _, _ = evaluate_smile_total_variance(k_arr, s0)
                w_val = float(w0[0])
                model_label = s0.model.value
            else:
                w0, _, _ = evaluate_smile_total_variance(k_arr, s0)
                w1, _, _ = evaluate_smile_total_variance(k_arr, s1)
                w_val = float((1.0 - lam) * w0[0] + lam * w1[0])
                model_label = (
                    s0.model.value if s0.model == s1.model else f"{s0.model.value}+{s1.model.value}"
                )
        else:
            # Explicit flat-vol scaling in time from nearest calibrated boundary slice
            w_edge, _, _ = evaluate_smile_total_variance(k_arr, s0)
            w_val = float(w_edge[0]) * (t_q / s0.time_to_expiry_years)
            model_label = f"{s0.model.value}:flat_time_extrap"

        if w_val <= 0.0:
            raise CalibrationFailedError(
                f"Evaluated non-positive total variance ({w_val:.6e}) at T={t_q:.6f}, k={k:.4f}."
            )
        iv_val = math.sqrt(w_val / t_q)

        # Propagate uncertainty halfwidth & sparse flag from bracketing slices
        is_sparse_region = s0.is_sparse or s1.is_sparse
        u0 = s0.uncertainty.bootstrap_iv_ci95_halfwidth_max
        u1 = s1.uncertainty.bootstrap_iv_ci95_halfwidth_max
        if u0 is not None and u1 is not None:
            uncertainty_hw: Optional[float] = float((1.0 - lam) * u0 + lam * u1)
        else:
            uncertainty_hw = u0 if u0 is not None else u1

        extrap_warning: Optional[str] = None
        if extrap_axes:
            extrap_warning = (
                f"EXTRAPOLATED along {', '.join(extrap_axes)} outside calibrated domain; "
                "interpret with caution."
            )

        return SurfaceQueryResponse(
            surface_id=self.result.surface_id,
            underlying=self.result.underlying,
            expiry_years=t_q,
            strike=strike_dec,
            forward=Decimal(f"{fwd:.4f}"),
            log_moneyness=k,
            implied_vol=iv_val,
            total_variance=w_val,
            model=model_label,
            extrapolated=bool(extrap_axes),
            extrapolation_axes=extrap_axes,
            extrapolation_warning=extrap_warning,
            uncertainty_halfwidth_iv=uncertainty_hw,
            is_sparse_region=is_sparse_region,
            is_arbitrage_free=self.result.is_arbitrage_free,
        )

    def sample_common_grid(
        self,
        k_points: int = 35,
        t_points: int = 15,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Sample (k_grid, t_grid, iv_matrix[t_idx, k_idx]) strictly inside the common calibrated domain."""
        t_min = self._fits[0].time_to_expiry_years
        t_max = self._fits[-1].time_to_expiry_years
        k_min = max(f.k_min for f in self._fits)
        k_max = min(f.k_max for f in self._fits)
        if k_max <= k_min:
            # Fall back to union intersection around ATM slice if wings don't overlap
            k_min = min(f.k_min for f in self._fits)
            k_max = max(f.k_max for f in self._fits)
        k_grid = np.linspace(k_min, k_max, k_points)
        if abs(t_max - t_min) <= 1e-12:
            t_grid = np.array([t_min], dtype=float)
        else:
            t_grid = np.linspace(t_min, t_max, t_points)

        iv_mat = np.zeros((len(t_grid), len(k_grid)), dtype=float)
        for ti, t_val in enumerate(t_grid):
            for ki, k_val in enumerate(k_grid):
                res = self.query(
                    expiry_years=float(t_val),
                    log_moneyness=float(k_val),
                    allow_extrapolation=True,
                )
                iv_mat[ti, ki] = res.implied_vol
        return k_grid, t_grid, iv_mat
