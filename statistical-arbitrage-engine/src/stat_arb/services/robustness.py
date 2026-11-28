"""M5 + Stretch — Walk-forward orchestrator, naive baselines, regime sensitivity, rolling stability & block bootstrap."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import polars as pl
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller

from stat_arb.adapters.base import BorrowAdapter, InstrumentMasterAdapter, MarketDataAdapter
from stat_arb.config import RunConfig
from stat_arb.domain.contracts import (
    BaselineComparison,
    BootstrapInterval,
    CointegrationFit,
    PairCandidate,
    PaperTrade,
    RegimeSlice,
    RobustnessReport,
    RollingStabilityPoint,
    UniverseSnapshot,
)
from stat_arb.errors import ErrorCode, require
from stat_arb.observability import JobMetrics, StructuredLogger, new_correlation_id
from stat_arb.services.backtest import FoldBacktestResult, run_fold_paper_backtest
from stat_arb.services.cointegration import fit_cointegration_batch
from stat_arb.services.universe import build_point_in_time_universe, screen_pair_candidates

_PAISA = Decimal("0.01")
_DISCLAIMER = (
    "RESEARCH SIMULATION ONLY: Synthetic offline Indian equity fixtures. "
    "Results are not investment advice, do not imply future profitability, and "
    "do not represent live broker execution or verified SLBM inventory."
)


def _q_inr(val: Decimal) -> Decimal:
    return val.quantize(_PAISA, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class WalkForwardRunResult:
    report: RobustnessReport
    fold_results: Tuple[FoldBacktestResult, ...]
    snapshots: Tuple[UniverseSnapshot, ...]
    fits_by_fold: Dict[int, Tuple[CointegrationFit, ...]]
    candidates_by_fold: Dict[int, Tuple[PairCandidate, ...]]


def generate_walk_forward_folds(
    trading_dates: Sequence[date],
    train_window_days: int,
    test_window_days: int,
    step_days: int,
    purge_days: int = 1,
) -> List[Tuple[date, date, date, date]]:
    """Build non-overlapping walk-forward (train_start, train_end, test_start, test_end) folds."""
    n = len(trading_dates)
    folds: List[Tuple[date, date, date, date]] = []
    start_idx = 0
    while True:
        train_end_idx = start_idx + train_window_days - 1
        test_start_idx = train_end_idx + 1 + purge_days
        test_end_idx = test_start_idx + test_window_days - 1
        if test_end_idx >= n:
            break
        folds.append(
            (
                trading_dates[start_idx],
                trading_dates[train_end_idx],
                trading_dates[test_start_idx],
                trading_dates[test_end_idx],
            )
        )
        start_idx += step_days
    require(
        len(folds) > 0,
        ErrorCode.INSUFFICIENT_OBSERVATIONS,
        "Not enough trading dates to construct at least one walk-forward fold",
        trading_days=n,
        train_window_days=train_window_days,
        test_window_days=test_window_days,
    )
    return folds


def _annualized_sharpe(daily_returns: Sequence[float]) -> Optional[float]:
    if len(daily_returns) < 2:
        return None
    arr = np.array(daily_returns, dtype=np.float64)
    std = float(np.std(arr, ddof=1))
    if std <= 1e-12:
        return None
    return round(float(np.mean(arr) / std) * math.sqrt(252.0), 4)


def _max_drawdown_from_returns(daily_returns: Sequence[float]) -> float:
    if not daily_returns:
        return 0.0
    wealth = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in daily_returns:
        wealth *= 1.0 + r
        if wealth > peak:
            peak = wealth
        if peak > 0.0:
            max_dd = max(max_dd, (peak - wealth) / peak * 100.0)
    return round(max_dd, 4)


def _cumulative_return_pct(daily_returns: Sequence[float]) -> float:
    wealth = 1.0
    for r in daily_returns:
        wealth *= 1.0 + r
    return round((wealth - 1.0) * 100.0, 4)


def _compute_equal_weight_universe_returns(
    market_adapter: MarketDataAdapter,
    instrument_ids: Sequence[str],
    oos_dates: Sequence[date],
) -> List[float]:
    if not oos_dates or not instrument_ids:
        return []
    df = market_adapter.get_bars_frame(instrument_ids, oos_dates[0], oos_dates[-1])
    valid_df = df.filter(pl.col("adj_close_inr").is_not_null() & (~pl.col("is_suspended")))
    prices_by_inst: Dict[str, Dict[date, float]] = {}
    for row in valid_df.select(["instrument_id", "trade_date", "adj_close_inr"]).iter_rows():
        prices_by_inst.setdefault(str(row[0]), {})[date.fromisoformat(str(row[1]))] = float(
            Decimal(str(row[2]))
        )

    daily_rets: List[float] = [0.0]
    for i in range(1, len(oos_dates)):
        d_prev = oos_dates[i - 1]
        d_cur = oos_dates[i]
        rets = []
        for iid in instrument_ids:
            p_prev = prices_by_inst.get(iid, {}).get(d_prev)
            p_cur = prices_by_inst.get(iid, {}).get(d_cur)
            if p_prev and p_cur and p_prev > 0.0:
                rets.append((p_cur - p_prev) / p_prev)
        daily_rets.append(float(np.mean(rets)) if rets else 0.0)
    return daily_rets


def _compute_naive_ratio_baseline_returns(
    market_adapter: MarketDataAdapter,
    candidates_by_fold: Dict[int, Tuple[PairCandidate, ...]],
    fold_results: Sequence[FoldBacktestResult],
) -> List[float]:
    """Naive baseline: top-2 correlated pairs with 1:1 unhedged ratio, no cointegration filter."""
    all_rets: List[float] = []
    for f_res in fold_results:
        cands = sorted(
            candidates_by_fold.get(f_res.metrics.fold_index, ()),
            key=lambda c: -(c.correlation or -1.0),
        )[:2]
        if not cands or not f_res.daily_dates:
            all_rets.extend([0.0] * len(f_res.daily_dates))
            continue

        inst_ids = sorted({i for c in cands for i in (c.y_instrument_id, c.x_instrument_id)})
        df = market_adapter.get_bars_frame(inst_ids, f_res.daily_dates[0], f_res.daily_dates[-1])
        px_map: Dict[str, Dict[date, float]] = {}
        for row in (
            df.filter(pl.col("adj_close_inr").is_not_null())
            .select(["instrument_id", "trade_date", "adj_close_inr"])
            .iter_rows()
        ):
            px_map.setdefault(str(row[0]), {})[date.fromisoformat(str(row[1]))] = float(
                Decimal(str(row[2]))
            )

        fold_rets = [0.0]
        for i in range(1, len(f_res.daily_dates)):
            d0, d1 = f_res.daily_dates[i - 1], f_res.daily_dates[i]
            day_pair_rets = []
            for c in cands:
                y0, y1 = (
                    px_map.get(c.y_instrument_id, {}).get(d0),
                    px_map.get(c.y_instrument_id, {}).get(d1),
                )
                x0, x1 = (
                    px_map.get(c.x_instrument_id, {}).get(d0),
                    px_map.get(c.x_instrument_id, {}).get(d1),
                )
                if y0 and y1 and x0 and x1 and y0 > 0 and x0 > 0:
                    # Simple 1-day reversal on 1:1 spread (no cointegration or cost optimization)
                    r_y = (y1 - y0) / y0
                    r_x = (x1 - x0) / x0
                    day_pair_rets.append(0.5 * (r_y - r_x) - 0.0005)
            fold_rets.append(float(np.mean(day_pair_rets)) if day_pair_rets else 0.0)
        all_rets.extend(fold_rets)
    return all_rets


def compute_regime_sensitivity(
    strategy_returns: Sequence[float],
    market_returns: Sequence[float],
    vol_window: int = 20,
) -> Tuple[RegimeSlice, ...]:
    """Slice OOS strategy performance by market volatility and trend regimes."""
    n = min(len(strategy_returns), len(market_returns))
    if n < 5:
        return ()

    strat = np.array(strategy_returns[:n], dtype=np.float64)
    mkt = np.array(market_returns[:n], dtype=np.float64)

    rolling_vol = np.zeros(n, dtype=np.float64)
    rolling_trend = np.zeros(n, dtype=np.float64)
    for i in range(n):
        w_start = max(0, i - vol_window + 1)
        window_mkt = mkt[w_start : i + 1]
        rolling_vol[i] = float(np.std(window_mkt, ddof=1)) if len(window_mkt) > 1 else 0.0
        rolling_trend[i] = float(np.sum(window_mkt))

    vol_median = float(np.median(rolling_vol[min(vol_window, n - 1) :]))

    masks = {
        "LOW_VOL_REGIME": rolling_vol <= vol_median,
        "HIGH_VOL_REGIME": rolling_vol > vol_median,
        "UPTREND_REGIME": rolling_trend >= 0.0,
        "DOWNTREND_REGIME": rolling_trend < 0.0,
    }

    slices: List[RegimeSlice] = []
    for name, mask in masks.items():
        sub = strat[mask]
        if len(sub) == 0:
            continue
        mean_bps = round(float(np.mean(sub)) * 10000.0, 4)
        cum_pct = _cumulative_return_pct(sub.tolist())
        ann_vol = (
            round(float(np.std(sub, ddof=1)) * math.sqrt(252.0) * 100.0, 4) if len(sub) > 1 else 0.0
        )
        slices.append(
            RegimeSlice(
                regime_name=name,
                trading_days=int(len(sub)),
                mean_daily_return_bps=mean_bps,
                cumulative_return_pct=cum_pct,
                annualized_volatility_pct=ann_vol,
            )
        )
    return tuple(slices)


def compute_rolling_stability(
    market_adapter: MarketDataAdapter,
    fold_results: Sequence[FoldBacktestResult],
    fits_by_fold: Dict[int, Tuple[CointegrationFit, ...]],
    candidates_by_fold: Dict[int, Tuple[PairCandidate, ...]],
    window_days: int = 60,
) -> Tuple[RollingStabilityPoint, ...]:
    """Stretch goal: monitor rolling beta drift & rolling ADF stability across OOS folds."""
    points: List[RollingStabilityPoint] = []
    for f_res in fold_results:
        idx = f_res.metrics.fold_index
        cand_map = {c.pair_id: c for c in candidates_by_fold.get(idx, ())}
        fit_map = {f.pair_id: f for f in fits_by_fold.get(idx, ())}

        for pair_id in f_res.metrics.feasible_pairs:
            fit = fit_map.get(pair_id)
            cand = cand_map.get(pair_id)
            if fit is None or cand is None or not f_res.daily_dates:
                continue

            # Query trailing history ending at test_end (causal rolling window at test_end)
            df = market_adapter.get_bars_frame(
                [cand.y_instrument_id, cand.x_instrument_id],
                f_res.metrics.train_start,
                f_res.metrics.test_end,
            )
            valid_df = df.filter(pl.col("adj_close_inr").is_not_null())
            px_y: Dict[date, float] = {}
            px_x: Dict[date, float] = {}
            for row in valid_df.select(
                ["instrument_id", "trade_date", "adj_close_inr"]
            ).iter_rows():
                iid, td, px = (
                    str(row[0]),
                    date.fromisoformat(str(row[1])),
                    float(Decimal(str(row[2]))),
                )
                if iid == cand.y_instrument_id:
                    px_y[td] = px
                elif iid == cand.x_instrument_id:
                    px_x[td] = px

            common = sorted(set(px_y.keys()) & set(px_x.keys()))
            # Evaluate stability at end of each fold's test window using trailing window_days
            tail = common[-window_days:]
            if len(tail) < 30:
                continue
            y_arr = np.array([px_y[d] for d in tail], dtype=np.float64)
            x_arr = np.array([px_x[d] for d in tail], dtype=np.float64)
            if fit.hedge_ratio.use_log_prices:
                y_arr = np.log(y_arr)
                x_arr = np.log(x_arr)

            res = sm.OLS(y_arr, sm.add_constant(x_arr)).fit()
            rolling_beta = float(res.params[1])
            train_beta = float(fit.hedge_ratio.beta)
            drift_pct = (
                ((rolling_beta - train_beta) / abs(train_beta)) * 100.0
                if abs(train_beta) > 1e-9
                else 0.0
            )
            resid = y_arr - (float(res.params[0]) + rolling_beta * x_arr)
            if float(np.std(resid, ddof=1)) > 1e-12:
                adf_p = float(adfuller(resid, regression="c", autolag="AIC")[1])
            else:
                adf_p = 1.0

            is_stable = abs(drift_pct) <= 25.0 and adf_p <= 0.10
            points.append(
                RollingStabilityPoint(
                    pair_id=pair_id,
                    as_of_date=tail[-1],
                    rolling_beta=round(rolling_beta, 6),
                    beta_drift_pct=round(drift_pct, 4),
                    rolling_adf_pvalue=round(min(1.0, max(0.0, adf_p)), 6),
                    is_stable=is_stable,
                )
            )
    return tuple(points)


def compute_block_bootstrap_intervals(
    daily_returns: Sequence[float],
    block_size: int = 10,
    num_samples: int = 200,
    seed: int = 20261128,
) -> Tuple[BootstrapInterval, ...]:
    """Stretch goal: deterministic moving block-bootstrap 95% confidence intervals."""
    n = len(daily_returns)
    if n < max(10, block_size):
        return ()

    arr = np.array(daily_returns, dtype=np.float64)
    rng = np.random.default_rng(seed)
    num_blocks = math.ceil(n / float(block_size))
    max_start = max(1, n - block_size + 1)

    boot_cum_returns: List[float] = []
    boot_sharpes: List[float] = []

    for _ in range(num_samples):
        starts = rng.integers(0, max_start, size=num_blocks)
        sampled = np.concatenate([arr[s : s + block_size] for s in starts])[:n]
        boot_cum_returns.append(float((np.prod(1.0 + sampled) - 1.0) * 100.0))
        std = float(np.std(sampled, ddof=1))
        if std > 1e-12:
            boot_sharpes.append(float((np.mean(sampled) / std) * math.sqrt(252.0)))

    intervals: List[BootstrapInterval] = [
        BootstrapInterval(
            metric_name="oos_cumulative_net_return_pct",
            point_estimate=_cumulative_return_pct(daily_returns),
            ci_lower_95=round(float(np.percentile(boot_cum_returns, 2.5)), 4),
            ci_upper_95=round(float(np.percentile(boot_cum_returns, 97.5)), 4),
            block_size=block_size,
            num_samples=num_samples,
            seed=seed,
        )
    ]
    if boot_sharpes:
        pt_sharpe = _annualized_sharpe(daily_returns) or 0.0
        intervals.append(
            BootstrapInterval(
                metric_name="oos_annualized_net_sharpe",
                point_estimate=pt_sharpe,
                ci_lower_95=round(float(np.percentile(boot_sharpes, 2.5)), 4),
                ci_upper_95=round(float(np.percentile(boot_sharpes, 97.5)), 4),
                block_size=block_size,
                num_samples=len(boot_sharpes),
                seed=seed,
            )
        )
    return tuple(intervals)


def run_walk_forward_pipeline(
    instrument_adapter: InstrumentMasterAdapter,
    market_adapter: MarketDataAdapter,
    borrow_adapter: BorrowAdapter,
    config: RunConfig,
    logger: Optional[StructuredLogger] = None,
) -> WalkForwardRunResult:
    """Execute end-to-end M1-M5 walk-forward pipeline and build RobustnessReport."""
    config.validate()
    corr_id = logger.correlation_id if logger else new_correlation_id()
    log = logger or StructuredLogger("stat_arb.pipeline", correlation_id=corr_id)
    metrics = JobMetrics(correlation_id=corr_id)

    metrics.start_stage("total_pipeline")
    trading_dates = market_adapter.get_trading_dates()
    source_meta = borrow_adapter.get_source_metadata()
    metrics.freshness = {
        "min_trade_date": trading_dates[0].isoformat(),
        "max_trade_date": trading_dates[-1].isoformat(),
        "trading_days": len(trading_dates),
        "source": source_meta.get("source"),
    }

    folds = generate_walk_forward_folds(
        trading_dates=trading_dates,
        train_window_days=config.walk_forward.train_window_days,
        test_window_days=config.walk_forward.test_window_days,
        step_days=config.walk_forward.step_days,
        purge_days=config.walk_forward.purge_days,
    )
    log.info("walk_forward_started", folds=len(folds), mode=config.mode.value, seed=config.seed)

    fold_results: List[FoldBacktestResult] = []
    snapshots: List[UniverseSnapshot] = []
    fits_by_fold: Dict[int, Tuple[CointegrationFit, ...]] = {}
    candidates_by_fold: Dict[int, Tuple[PairCandidate, ...]] = {}
    all_oos_dates: List[date] = []
    all_oos_returns: List[float] = []
    all_eligible_ids: set[str] = set()

    for idx, (train_start, train_end, test_start, test_end) in enumerate(folds):
        metrics.inc("folds_processed")

        # M1: Point-in-time liquid universe strictly up to train_end
        metrics.start_stage("m1_universe")
        snapshot = build_point_in_time_universe(
            instrument_adapter=instrument_adapter,
            market_adapter=market_adapter,
            as_of_date=train_end,
            window_start_date=train_start,
            config=config.universe,
            mode=config.mode,
        )
        snapshots.append(snapshot)
        eligible_ids = [inst.instrument_id for inst in snapshot.eligible_instruments]
        all_eligible_ids.update(eligible_ids)

        # Fetch training bars STRICTLY <= train_end
        train_bars = market_adapter.get_bars_frame(eligible_ids, train_start, train_end)
        candidates = screen_pair_candidates(
            snapshot=snapshot,
            bars_frame=train_bars,
            train_start=train_start,
            train_end=train_end,
            same_sector_only=config.universe.same_sector_only,
            min_observations=config.cointegration.min_train_observations,
        )
        candidates_by_fold[idx] = tuple(candidates)
        metrics.inc("candidate_pairs_tested", len(candidates))
        metrics.stop_stage("m1_universe")

        # M2: Fit hedge ratios & cointegration strictly on [train_start, train_end]
        metrics.start_stage("m2_cointegration")
        fits = fit_cointegration_batch(
            candidates=candidates,
            bars_frame=train_bars,
            train_start=train_start,
            train_end=train_end,
            config=config.cointegration,
        )
        fits_by_fold[idx] = tuple(fits)
        selected_count = sum(1 for f in fits if f.selected)
        metrics.inc("pairs_selected", selected_count)
        metrics.stop_stage("m2_cointegration")

        # M3-M4: Paper backtest strictly on [test_start, test_end] with point-in-time borrow as of train_end
        metrics.start_stage("m3_m4_backtest")
        test_bars = market_adapter.get_bars_frame(eligible_ids, test_start, test_end)
        borrow_map = borrow_adapter.get_borrow_availability(eligible_ids, train_end)
        f_res = run_fold_paper_backtest(
            fold_index=idx,
            train_start=train_start,
            train_end=train_end,
            test_start=test_start,
            test_end=test_end,
            universe_size=len(eligible_ids),
            candidates=candidates,
            fits=fits,
            test_bars_frame=test_bars,
            borrow_map=borrow_map,
            backtest_cfg=config.backtest,
            cost_cfg=config.costs,
            execution_mode=config.mode.value,
        )
        fold_results.append(f_res)
        all_oos_dates.extend(f_res.daily_dates)
        all_oos_returns.extend(f_res.daily_returns)
        metrics.inc("trades_executed", f_res.metrics.trades_executed)
        metrics.inc("infeasible_pair_folds", len(f_res.metrics.infeasible_pairs))
        for w in f_res.metrics.warnings:
            metrics.add_warning(w)
        metrics.stop_stage("m3_m4_backtest")

        log.info(
            "fold_completed",
            fold_index=idx,
            train_end=train_end.isoformat(),
            selected=len(f_res.metrics.selected_pairs),
            feasible=len(f_res.metrics.feasible_pairs),
            infeasible=len(f_res.metrics.infeasible_pairs),
            trades=f_res.metrics.trades_executed,
            net_pnl_inr=str(f_res.metrics.net_pnl_inr),
        )

    # M5 + Stretch: Baselines, regime sensitivity, rolling stability & block bootstrap
    metrics.start_stage("m5_robustness")
    agg_gross = _q_inr(sum((fr.metrics.gross_pnl_inr for fr in fold_results), Decimal("0.00")))
    agg_costs = _q_inr(sum((fr.metrics.total_costs_inr for fr in fold_results), Decimal("0.00")))
    agg_net = _q_inr(sum((fr.metrics.net_pnl_inr for fr in fold_results), Decimal("0.00")))
    agg_net_ret_pct = _cumulative_return_pct(all_oos_returns)
    agg_sharpe = _annualized_sharpe(all_oos_returns)
    agg_max_dd = _max_drawdown_from_returns(all_oos_returns)
    total_trades = sum(fr.metrics.trades_executed for fr in fold_results)
    contains_hypothetical = any(fr.metrics.contains_hypothetical_shorts for fr in fold_results)

    ew_rets = _compute_equal_weight_universe_returns(
        market_adapter, sorted(all_eligible_ids), all_oos_dates
    )
    naive_pair_rets = _compute_naive_ratio_baseline_returns(
        market_adapter, candidates_by_fold, fold_results
    )

    ew_cum = _cumulative_return_pct(ew_rets)
    naive_cum = _cumulative_return_pct(naive_pair_rets)

    baselines = (
        BaselineComparison(
            baseline_name="equal_weight_liquid_universe",
            description="Equal-weight buy-and-hold across the point-in-time liquid universe over identical OOS dates",
            total_net_return_pct=ew_cum,
            annualized_sharpe=_annualized_sharpe(ew_rets),
            max_drawdown_pct=_max_drawdown_from_returns(ew_rets),
            excess_return_vs_baseline_pct=round(agg_net_ret_pct - ew_cum, 4),
        ),
        BaselineComparison(
            baseline_name="naive_correlation_1to1_pairs",
            description="Top-2 correlated pairs with naive 1:1 ratio and no cointegration/FDR filter",
            total_net_return_pct=naive_cum,
            annualized_sharpe=_annualized_sharpe(naive_pair_rets),
            max_drawdown_pct=_max_drawdown_from_returns(naive_pair_rets),
            excess_return_vs_baseline_pct=round(agg_net_ret_pct - naive_cum, 4),
        ),
        BaselineComparison(
            baseline_name="cash_zero_benchmark",
            description="Flat cash benchmark (0.0% return, 0.0% drawdown)",
            total_net_return_pct=0.0,
            annualized_sharpe=None,
            max_drawdown_pct=0.0,
            excess_return_vs_baseline_pct=agg_net_ret_pct,
        ),
    )

    regime_slices = compute_regime_sensitivity(all_oos_returns, ew_rets)
    rolling_stability = compute_rolling_stability(
        market_adapter=market_adapter,
        fold_results=fold_results,
        fits_by_fold=fits_by_fold,
        candidates_by_fold=candidates_by_fold,
        window_days=config.walk_forward.rolling_stability_window,
    )
    bootstrap_intervals = compute_block_bootstrap_intervals(
        daily_returns=all_oos_returns,
        block_size=config.walk_forward.bootstrap_block_size,
        num_samples=config.walk_forward.bootstrap_samples,
        seed=config.seed,
    )
    metrics.stop_stage("m5_robustness")
    metrics.stop_stage("total_pipeline")

    assumptions = (
        "All inputs are offline synthetic Indian equity fixtures; no live broker or exchange feeds were accessed.",
        "Hedge ratios, Engle-Granger/ADF tests, residual mean/std, and multiple-testing p-values are strictly fit on trade_date <= train_end.",
        f"Multiple-testing control uses {config.cointegration.multiple_testing.value} at alpha={config.cointegration.alpha}.",
        f"Short borrow policy is '{config.backtest.borrow_policy.value}': missing borrow data either blocks short simulation or flags hypothetical unverified shorts.",
        "Transaction costs include illustrative NSE cash equity statutory charges (brokerage, STT, exchange txn, SEBI fee, stamp duty, 18% GST), 5 bps slippage, and SLBM borrow carry in exact Decimal INR.",
        "Broker APIs (Zerodha/Upstox/Groww/Dhan) are unverified in offline mode; write/order placement is disabled at the transport boundary.",
        "Block-bootstrap intervals quantify sampling uncertainty on synthetic OOS returns and do not imply live profitability.",
    )

    report = RobustnessReport(
        report_id=f"rep_{corr_id}",
        generated_at_utc=datetime.now(timezone.utc),
        execution_mode=config.mode.value,
        disclaimer=_DISCLAIMER,
        config=config.to_dict(),
        source_metadata=source_meta,
        folds=tuple(fr.metrics for fr in fold_results),
        aggregate_gross_pnl_inr=agg_gross,
        aggregate_total_costs_inr=agg_costs,
        aggregate_net_pnl_inr=agg_net,
        aggregate_net_return_pct=agg_net_ret_pct,
        aggregate_sharpe_net=agg_sharpe,
        aggregate_max_drawdown_pct=agg_max_dd,
        total_trades=total_trades,
        contains_hypothetical_shorts=contains_hypothetical,
        baselines=baselines,
        regime_sensitivity=regime_slices,
        rolling_stability=rolling_stability,
        bootstrap_intervals=bootstrap_intervals,
        assumptions=assumptions,
        observability=metrics.to_dict(),
    )

    return WalkForwardRunResult(
        report=report,
        fold_results=tuple(fold_results),
        snapshots=tuple(snapshots),
        fits_by_fold=fits_by_fold,
        candidates_by_fold=candidates_by_fold,
    )


def collect_all_trades(result: WalkForwardRunResult) -> List[PaperTrade]:
    trades: List[PaperTrade] = []
    for fr in result.fold_results:
        trades.extend(fr.trades)
    return trades
