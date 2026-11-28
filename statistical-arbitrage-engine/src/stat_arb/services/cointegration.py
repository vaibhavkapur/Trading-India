"""M2 — Training-window-only hedge ratio estimation, cointegration tests, and FDR control.

All parameters (OLS beta, intercept, spread mean/std, half-life, Engle-Granger/ADF tests,
and multiple-testing adjusted p-values) are strictly estimated on observations with
``trade_date <= train_end``. Any observation with ``trade_date > train_end`` triggers
``ErrorCode.LOOKAHEAD_VIOLATION``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional, Sequence

import numpy as np
import polars as pl
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller, coint

from stat_arb.config import CointegrationConfig, MultipleTestingMethod
from stat_arb.domain.contracts import CointegrationFit, HedgeRatio, PairCandidate
from stat_arb.domain.validation import assert_finite_series, assert_no_lookahead
from stat_arb.errors import ErrorCode, StatArbError, require

_DEC6 = Decimal("0.000001")


def _to_dec6(val: float) -> Decimal:
    return Decimal(str(round(val, 8))).quantize(_DEC6, rounding=ROUND_HALF_UP)


def adjust_pvalues(
    pvalues: Sequence[float],
    method: MultipleTestingMethod,
) -> List[float]:
    """Compute Benjamini-Hochberg FDR or Bonferroni adjusted p-values."""
    m = len(pvalues)
    if m == 0:
        return []

    for p in pvalues:
        require(
            math.isfinite(p) and 0.0 <= p <= 1.0,
            ErrorCode.INVALID_INPUT,
            f"Invalid p-value {p}; expected finite value in [0, 1]",
        )

    if method == MultipleTestingMethod.BONFERRONI:
        return [min(1.0, float(p) * m) for p in pvalues]

    # Benjamini-Hochberg step-up procedure
    indexed = sorted(enumerate(pvalues), key=lambda kv: kv[1])
    adjusted = [1.0] * m
    running_min = 1.0
    for rank_rev in range(m, 0, -1):
        orig_idx, pval = indexed[rank_rev - 1]
        bh_val = min(1.0, (m / float(rank_rev)) * float(pval))
        running_min = min(running_min, bh_val)
        adjusted[orig_idx] = running_min
    return adjusted


def estimate_ou_half_life(spread: np.ndarray) -> Optional[float]:
    """Estimate mean-reversion half-life (in trading days) via AR(1) / OU regression.

    Fits: delta_s_t = c + gamma * s_{t-1} + eps_t.
    Mean-reversion requires -1 < gamma < 0; discrete half-life = -ln(2) / ln(1 + gamma).
    Returns None when the series is non-mean-reverting (gamma >= 0) or explosive.
    """
    if len(spread) < 10:
        return None
    lagged = spread[:-1]
    delta = np.diff(spread)
    if float(np.std(lagged)) <= 1e-12:
        return None
    X = sm.add_constant(lagged)
    res = sm.OLS(delta, X).fit()
    gamma = float(res.params[1])
    if not math.isfinite(gamma) or gamma >= -1e-6 or gamma <= -0.9999:
        return None
    phi = 1.0 + gamma
    if phi <= 0.0 or phi >= 1.0:
        return None
    half_life = -math.log(2.0) / math.log(phi)
    if not math.isfinite(half_life) or half_life <= 0.0:
        return None
    return float(half_life)


@dataclass
class _RawFit:
    candidate: PairCandidate
    hedge_ratio: HedgeRatio
    eg_stat: float
    eg_pvalue: float
    adf_stat: float
    adf_pvalue: float
    half_life_days: Optional[float]
    spread_mean: Decimal
    spread_std: Decimal


def _fit_single_pair_raw(
    candidate: PairCandidate,
    dates: Sequence[date],
    y_prices: np.ndarray,
    x_prices: np.ndarray,
    config: CointegrationConfig,
) -> _RawFit:
    assert_no_lookahead(dates, candidate.train_end, f"fit_cointegration:{candidate.pair_id}")
    require(
        len(dates) == len(y_prices) == len(x_prices),
        ErrorCode.INVALID_INPUT,
        "Mismatched series lengths in cointegration fit",
        pair_id=candidate.pair_id,
    )
    require(
        len(dates) >= config.min_train_observations,
        ErrorCode.INSUFFICIENT_OBSERVATIONS,
        f"Need >= {config.min_train_observations} training bars, got {len(dates)}",
        pair_id=candidate.pair_id,
    )

    y_arr = np.log(y_prices) if config.use_log_prices else y_prices.astype(np.float64)
    x_arr = np.log(x_prices) if config.use_log_prices else x_prices.astype(np.float64)
    assert_finite_series(y_arr.tolist(), f"{candidate.y_symbol}_train")
    assert_finite_series(x_arr.tolist(), f"{candidate.x_symbol}_train")

    # OLS hedge ratio: Y = intercept + beta * X + residual
    X_design = sm.add_constant(x_arr)
    ols_res = sm.OLS(y_arr, X_design).fit()
    intercept = float(ols_res.params[0])
    beta = float(ols_res.params[1])
    beta_se = (
        float(ols_res.bse[1]) if len(ols_res.bse) > 1 and math.isfinite(ols_res.bse[1]) else None
    )
    r_squared = float(ols_res.rsquared) if math.isfinite(ols_res.rsquared) else 0.0

    residuals = y_arr - (intercept + beta * x_arr)
    spread_mean = float(np.mean(residuals))
    spread_std = float(np.std(residuals, ddof=1))

    # Engle-Granger cointegration test (MacKinnon critical values accounting for estimated beta)
    eg_stat_raw, eg_pval_raw, _ = coint(y_arr, x_arr, trend="c", autolag="AIC")
    eg_stat = float(eg_stat_raw) if math.isfinite(eg_stat_raw) else 0.0
    eg_pval = float(eg_pval_raw) if math.isfinite(eg_pval_raw) else 1.0
    eg_pval = min(1.0, max(0.0, eg_pval))

    # Residual ADF diagnostic
    if spread_std > 1e-12:
        adf_out = adfuller(residuals, regression="c", autolag="AIC")
        adf_stat = float(adf_out[0]) if math.isfinite(adf_out[0]) else 0.0
        adf_pval = float(adf_out[1]) if math.isfinite(adf_out[1]) else 1.0
        adf_pval = min(1.0, max(0.0, adf_pval))
    else:
        adf_stat = 0.0
        adf_pval = 1.0

    half_life = estimate_ou_half_life(residuals)

    hedge_ratio = HedgeRatio(
        pair_id=candidate.pair_id,
        train_start=candidate.train_start,
        train_end=candidate.train_end,
        beta=_to_dec6(beta),
        intercept=_to_dec6(intercept),
        beta_std_error=_to_dec6(beta_se) if beta_se is not None else None,
        r_squared=round(r_squared, 6),
        use_log_prices=config.use_log_prices,
        observations=len(dates),
    )

    return _RawFit(
        candidate=candidate,
        hedge_ratio=hedge_ratio,
        eg_stat=round(eg_stat, 6),
        eg_pvalue=round(eg_pval, 8),
        adf_stat=round(adf_stat, 6),
        adf_pvalue=round(adf_pval, 8),
        half_life_days=round(half_life, 4) if half_life is not None else None,
        spread_mean=_to_dec6(spread_mean),
        spread_std=_to_dec6(spread_std),
    )


def fit_cointegration_batch(
    candidates: Sequence[PairCandidate],
    bars_frame: pl.DataFrame,
    train_start: date,
    train_end: date,
    config: CointegrationConfig,
) -> List[CointegrationFit]:
    """Fit all candidate pairs strictly on ``[train_start, train_end]`` with multiple-testing control."""
    if not candidates:
        return []

    # Hard lookahead guard on the entire incoming DataFrame
    if bars_frame.height > 0:
        max_date_str = str(bars_frame["trade_date"].max())
        assert_no_lookahead(
            [date.fromisoformat(max_date_str)],
            train_end,
            "fit_cointegration_batch.bars_frame",
        )

    # Extract clean per-instrument series strictly within [train_start, train_end]
    valid_df = bars_frame.filter(
        (pl.col("trade_date") >= train_start.isoformat())
        & (pl.col("trade_date") <= train_end.isoformat())
        & pl.col("adj_close_inr").is_not_null()
        & (~pl.col("is_suspended"))
    )
    series_by_inst: Dict[str, Dict[date, float]] = {}
    for row in valid_df.select(["instrument_id", "trade_date", "adj_close_inr"]).iter_rows():
        iid = str(row[0])
        td = date.fromisoformat(str(row[1]))
        px = float(Decimal(str(row[2])))
        series_by_inst.setdefault(iid, {})[td] = px

    raw_fits: List[_RawFit] = []
    for cand in candidates:
        if cand.train_end != train_end:
            raise StatArbError(
                ErrorCode.LOOKAHEAD_VIOLATION,
                f"Candidate {cand.pair_id} train_end {cand.train_end} != fold train_end {train_end}",
                pair_id=cand.pair_id,
            )
        map_y = series_by_inst.get(cand.y_instrument_id, {})
        map_x = series_by_inst.get(cand.x_instrument_id, {})
        common_dates = sorted(set(map_y.keys()) & set(map_x.keys()))
        if len(common_dates) < config.min_train_observations:
            continue
        y_arr = np.array([map_y[d] for d in common_dates], dtype=np.float64)
        x_arr = np.array([map_x[d] for d in common_dates], dtype=np.float64)
        raw_fits.append(_fit_single_pair_raw(cand, common_dates, y_arr, x_arr, config))

    if not raw_fits:
        return []

    num_hypotheses = len(raw_fits)
    adj_pvalues = adjust_pvalues([rf.eg_pvalue for rf in raw_fits], config.multiple_testing)

    fits: List[CointegrationFit] = []
    for rf, adj_p in zip(raw_fits, adj_pvalues):
        reasons: List[str] = []
        beta_f = float(rf.hedge_ratio.beta)
        if adj_p > config.alpha:
            reasons.append("FAILED_MULTIPLE_TESTING_FDR")
        if rf.candidate.correlation is None or rf.candidate.correlation < config.min_correlation:
            reasons.append("LOW_CORRELATION")
        if beta_f < config.min_hedge_ratio or beta_f > config.max_hedge_ratio:
            reasons.append("HEDGE_RATIO_OUT_OF_BOUNDS")
        if rf.half_life_days is None:
            reasons.append("NON_MEAN_REVERTING")
        elif (
            rf.half_life_days < config.min_half_life_days
            or rf.half_life_days > config.max_half_life_days
        ):
            reasons.append("HALF_LIFE_OUT_OF_BOUNDS")
        if rf.spread_std <= Decimal("0"):
            reasons.append("DEGENERATE_SPREAD_STD")

        selected = len(reasons) == 0
        fit_id = f"fit_{rf.candidate.pair_id}_{train_end.isoformat()}"
        fits.append(
            CointegrationFit(
                fit_id=fit_id,
                pair_id=rf.candidate.pair_id,
                train_start=train_start,
                train_end=train_end,
                hedge_ratio=rf.hedge_ratio,
                eg_test_stat=rf.eg_stat,
                eg_pvalue=rf.eg_pvalue,
                adf_test_stat=rf.adf_stat,
                adf_pvalue=rf.adf_pvalue,
                adjusted_pvalue=round(adj_p, 8),
                multiple_testing_method=config.multiple_testing.value,
                num_hypotheses_tested=num_hypotheses,
                half_life_days=rf.half_life_days,
                spread_mean=rf.spread_mean,
                spread_std=rf.spread_std,
                selected=selected,
                rejection_reasons=tuple(reasons),
            )
        )

    # Deterministic ranking: selected first, then lowest adjusted p-value, then pair_id
    fits.sort(key=lambda f: (not f.selected, f.adjusted_pvalue, f.pair_id))
    return fits
