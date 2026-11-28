"""M3-M4 — Walk-forward paper backtest engine with exposure caps, borrow checks, and exact INR ledger."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import polars as pl

from stat_arb.config import BacktestConfig, TradingCostConfig
from stat_arb.domain.contracts import (
    BorrowAvailabilityRecord,
    CointegrationFit,
    FoldMetrics,
    PairCandidate,
    PaperTrade,
    SignalAction,
    SpreadSignal,
)
from stat_arb.errors import ErrorCode, StatArbError, require
from stat_arb.services.borrow_costs import (
    PairFeasibilityAssessment,
    assess_pair_feasibility,
    compute_round_trip_costs,
)
from stat_arb.services.signals import evaluate_signal

_PAISA = Decimal("0.01")


def _q_inr(val: Decimal) -> Decimal:
    return val.quantize(_PAISA, rounding=ROUND_HALF_UP)


@dataclass
class _OpenPosition:
    pair_id: str
    fit: CointegrationFit
    feasibility: PairFeasibilityAssessment
    direction: int  # +1 long spread (long Y, short X), -1 short spread
    entry_date: date
    y_qty: int
    x_qty: int
    y_entry_inr: Decimal
    x_entry_inr: Decimal
    days_held: int = 0


@dataclass(frozen=True)
class FoldBacktestResult:
    metrics: FoldMetrics
    trades: Tuple[PaperTrade, ...]
    signals: Tuple[SpreadSignal, ...]
    daily_dates: Tuple[date, ...]
    daily_returns: Tuple[float, ...]
    daily_equity_inr: Tuple[Decimal, ...]
    feasibility_by_pair: Dict[str, PairFeasibilityAssessment]


def _compute_max_drawdown_pct(equity_curve: Sequence[Decimal]) -> float:
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    max_dd = 0.0
    for eq in equity_curve:
        if eq > peak:
            peak = eq
        if peak > Decimal("0"):
            dd = float((peak - eq) / peak) * 100.0
            if dd > max_dd:
                max_dd = dd
    return round(max_dd, 4)


def _compute_annualized_sharpe(daily_returns: Sequence[float]) -> Optional[float]:
    if len(daily_returns) < 2:
        return None
    arr = np.array(daily_returns, dtype=np.float64)
    std = float(np.std(arr, ddof=1))
    if std <= 1e-12:
        return None
    mean = float(np.mean(arr))
    return round((mean / std) * math.sqrt(252.0), 4)


def run_fold_paper_backtest(
    fold_index: int,
    train_start: date,
    train_end: date,
    test_start: date,
    test_end: date,
    universe_size: int,
    candidates: Sequence[PairCandidate],
    fits: Sequence[CointegrationFit],
    test_bars_frame: pl.DataFrame,
    borrow_map: Dict[str, Optional[BorrowAvailabilityRecord]],
    backtest_cfg: BacktestConfig,
    cost_cfg: TradingCostConfig,
    execution_mode: str = "fixture",
) -> FoldBacktestResult:
    """Execute paper backtest strictly on ``[test_start, test_end]`` using training-window fits."""
    require(
        test_start > train_end,
        ErrorCode.LOOKAHEAD_VIOLATION,
        "test_start must be strictly greater than train_end",
        train_end=train_end.isoformat(),
        test_start=test_start.isoformat(),
    )

    candidate_by_pair: Dict[str, PairCandidate] = {c.pair_id: c for c in candidates}
    selected_fits = [f for f in fits if f.selected]

    # Build daily price lookup for test window
    price_by_date_inst: Dict[date, Dict[str, Tuple[Decimal, datetime]]] = {}
    test_dates_set = set()
    valid_test_df = test_bars_frame.filter(
        (pl.col("trade_date") >= test_start.isoformat())
        & (pl.col("trade_date") <= test_end.isoformat())
        & pl.col("adj_close_inr").is_not_null()
        & (~pl.col("is_suspended"))
    )
    for row in valid_test_df.select(
        ["instrument_id", "trade_date", "adj_close_inr", "observation_time_utc"]
    ).iter_rows():
        iid = str(row[0])
        td = date.fromisoformat(str(row[1]))
        px = Decimal(str(row[2]))
        obs_dt = datetime.fromisoformat(str(row[3]))
        if obs_dt.tzinfo is None:
            obs_dt = obs_dt.replace(tzinfo=timezone.utc)
        test_dates_set.add(td)
        price_by_date_inst.setdefault(td, {})[iid] = (px, obs_dt)

    test_dates = sorted(test_dates_set)

    # Assess borrow & cost feasibility for each selected pair using first available test price (or fallback)
    feasibility_by_pair: Dict[str, PairFeasibilityAssessment] = {}
    feasible_fits: List[CointegrationFit] = []
    infeasible_pairs: Dict[str, str] = {}
    fold_warnings: List[str] = []

    for fit in selected_fits:
        cand = candidate_by_pair[fit.pair_id]
        y_ref = Decimal("1000.00")
        x_ref = Decimal("1000.00")
        for td in test_dates:
            day_px = price_by_date_inst.get(td, {})
            if cand.y_instrument_id in day_px and cand.x_instrument_id in day_px:
                y_ref = day_px[cand.y_instrument_id][0]
                x_ref = day_px[cand.x_instrument_id][0]
                break

        assessment = assess_pair_feasibility(
            fit=fit,
            y_borrow=borrow_map.get(cand.y_instrument_id),
            x_borrow=borrow_map.get(cand.x_instrument_id),
            y_ref_price_inr=y_ref,
            x_ref_price_inr=x_ref,
            backtest_cfg=backtest_cfg,
            cost_cfg=cost_cfg,
        )
        feasibility_by_pair[fit.pair_id] = assessment
        for w in assessment.warnings:
            if w not in fold_warnings:
                fold_warnings.append(w)

        if assessment.is_tradable:
            feasible_fits.append(fit)
        else:
            infeasible_pairs[fit.pair_id] = f"{assessment.feasibility.value}: {assessment.reason}"

    # Simulation state
    capital = backtest_cfg.initial_capital_inr
    realized_gross_pnl = Decimal("0.00")
    realized_costs = Decimal("0.00")
    realized_net_pnl = Decimal("0.00")
    open_positions: Dict[str, _OpenPosition] = {}
    completed_trades: List[PaperTrade] = []
    signals_log: List[SpreadSignal] = []

    daily_equity: List[Decimal] = []
    daily_returns: List[float] = []
    prev_equity = capital
    max_gross_exp_ratio = 0.0
    max_net_exp_ratio = 0.0
    trade_counter = 0

    def _current_exposures(
        day_prices: Dict[str, Tuple[Decimal, datetime]],
    ) -> Tuple[Decimal, Decimal]:
        gross = Decimal("0.00")
        net = Decimal("0.00")
        for pos in open_positions.values():
            cand = candidate_by_pair[pos.pair_id]
            y_px = day_prices.get(cand.y_instrument_id, (pos.y_entry_inr, None))[0]
            x_px = day_prices.get(cand.x_instrument_id, (pos.x_entry_inr, None))[0]
            y_val = y_px * Decimal(pos.y_qty)
            x_val = x_px * Decimal(pos.x_qty)
            gross += y_val + x_val
            if pos.direction == 1:
                net += y_val - x_val
            else:
                net += x_val - y_val
        return gross, net

    def _unrealized_pnl(day_prices: Dict[str, Tuple[Decimal, datetime]]) -> Decimal:
        mtm = Decimal("0.00")
        for pos in open_positions.values():
            cand = candidate_by_pair[pos.pair_id]
            y_px = day_prices.get(cand.y_instrument_id, (pos.y_entry_inr, None))[0]
            x_px = day_prices.get(cand.x_instrument_id, (pos.x_entry_inr, None))[0]
            if pos.direction == 1:
                mtm += (y_px - pos.y_entry_inr) * Decimal(pos.y_qty)
                mtm += (pos.x_entry_inr - x_px) * Decimal(pos.x_qty)
            else:
                mtm += (pos.y_entry_inr - y_px) * Decimal(pos.y_qty)
                mtm += (x_px - pos.x_entry_inr) * Decimal(pos.x_qty)
        return _q_inr(mtm)

    def _close_position(
        pos: _OpenPosition,
        exit_date: date,
        y_exit: Decimal,
        x_exit: Decimal,
        exit_reason: str,
    ) -> None:
        nonlocal realized_gross_pnl, realized_costs, realized_net_pnl, trade_counter
        trade_counter += 1
        if pos.direction == 1:
            gross = _q_inr(
                (y_exit - pos.y_entry_inr) * Decimal(pos.y_qty)
                + (pos.x_entry_inr - x_exit) * Decimal(pos.x_qty)
            )
            short_bps = (
                pos.feasibility.effective_x_borrow_bps
                or cost_cfg.default_hypothetical_borrow_bps_annual
            )
        else:
            gross = _q_inr(
                (pos.y_entry_inr - y_exit) * Decimal(pos.y_qty)
                + (x_exit - pos.x_entry_inr) * Decimal(pos.x_qty)
            )
            short_bps = (
                pos.feasibility.effective_y_borrow_bps
                or cost_cfg.default_hypothetical_borrow_bps_annual
            )

        holding_days = max(1, (exit_date - pos.entry_date).days)
        costs = compute_round_trip_costs(
            direction=pos.direction,
            y_qty=pos.y_qty,
            x_qty=pos.x_qty,
            y_entry_inr=pos.y_entry_inr,
            x_entry_inr=pos.x_entry_inr,
            y_exit_inr=y_exit,
            x_exit_inr=x_exit,
            holding_days=holding_days,
            short_borrow_bps_annual=short_bps,
            cost_cfg=cost_cfg,
        )
        net = _q_inr(gross - costs.total_cost_inr)
        gross_notional = _q_inr(
            pos.y_entry_inr * Decimal(pos.y_qty) + pos.x_entry_inr * Decimal(pos.x_qty)
        )
        realized_gross_pnl = _q_inr(realized_gross_pnl + gross)
        realized_costs = _q_inr(realized_costs + costs.total_cost_inr)
        realized_net_pnl = _q_inr(realized_net_pnl + net)

        completed_trades.append(
            PaperTrade(
                trade_id=f"trd_f{fold_index}_{trade_counter:04d}",
                pair_id=pos.pair_id,
                fit_id=pos.fit.fit_id,
                direction=pos.direction,
                entry_date=pos.entry_date,
                exit_date=exit_date,
                holding_days=holding_days,
                y_qty=pos.y_qty,
                x_qty=pos.x_qty,
                y_entry_inr=pos.y_entry_inr,
                x_entry_inr=pos.x_entry_inr,
                y_exit_inr=y_exit,
                x_exit_inr=x_exit,
                gross_notional_inr=gross_notional,
                gross_pnl_inr=gross,
                costs=costs,
                net_pnl_inr=net,
                exit_reason=exit_reason,
                feasibility=pos.feasibility.feasibility,
                is_hypothetical=pos.feasibility.is_hypothetical,
                warnings=pos.feasibility.warnings,
                execution_mode=execution_mode,
            )
        )

    for day_idx, td in enumerate(test_dates):
        day_prices = price_by_date_inst.get(td, {})
        is_last_day = day_idx == len(test_dates) - 1

        # 1. Evaluate exits on open positions first
        for pair_id in list(open_positions.keys()):
            pos = open_positions[pair_id]
            pos.days_held += 1
            cand = candidate_by_pair[pair_id]
            if cand.y_instrument_id not in day_prices or cand.x_instrument_id not in day_prices:
                continue
            y_px, obs_dt = day_prices[cand.y_instrument_id]
            x_px, _ = day_prices[cand.x_instrument_id]

            sig = evaluate_signal(
                fit=pos.fit,
                trade_date=td,
                observation_time_utc=obs_dt,
                y_price_inr=y_px,
                x_price_inr=x_px,
                current_direction=pos.direction,
                days_held=pos.days_held,
                config=backtest_cfg,
                execution_mode=execution_mode,
            )
            signals_log.append(sig)

            if sig.action in (SignalAction.EXIT, SignalAction.STOP_LOSS) or is_last_day:
                reason = sig.reason if sig.action != SignalAction.FLAT else "END_OF_FOLD_FLATTEN"
                _close_position(pos, td, y_px, x_px, reason)
                del open_positions[pair_id]

        # 2. Evaluate entries for feasible pairs (not on the final day)
        if not is_last_day:
            for fit in feasible_fits:
                if fit.pair_id in open_positions:
                    continue
                if len(open_positions) >= backtest_cfg.max_concurrent_pairs:
                    break
                cand = candidate_by_pair[fit.pair_id]
                if cand.y_instrument_id not in day_prices or cand.x_instrument_id not in day_prices:
                    continue
                y_px, obs_dt = day_prices[cand.y_instrument_id]
                x_px, _ = day_prices[cand.x_instrument_id]

                sig = evaluate_signal(
                    fit=fit,
                    trade_date=td,
                    observation_time_utc=obs_dt,
                    y_price_inr=y_px,
                    x_price_inr=x_px,
                    current_direction=0,
                    days_held=0,
                    config=backtest_cfg,
                    execution_mode=execution_mode,
                )
                if sig.action not in (
                    SignalAction.ENTER_LONG_SPREAD,
                    SignalAction.ENTER_SHORT_SPREAD,
                ):
                    continue

                direction = 1 if sig.action == SignalAction.ENTER_LONG_SPREAD else -1
                assessment = feasibility_by_pair[fit.pair_id]

                # Size position using pair allocation cap & hedge ratio beta
                cur_equity = capital + realized_net_pnl + _unrealized_pnl(day_prices)
                if cur_equity <= Decimal("0"):
                    continue
                pair_budget = cur_equity * backtest_cfg.max_pair_allocation_ratio
                beta_abs = abs(fit.hedge_ratio.beta)

                # Dollar-balanced or beta-weighted sizing:
                # y_notional = y_qty * y_px; x_notional = x_qty * x_px ≈ beta * y_qty * x_px
                # Keep beta hedge ratio exact in shares (x_qty = round(beta * y_qty)) for level OLS
                if fit.hedge_ratio.use_log_prices:
                    y_budget = pair_budget / (Decimal("1") + beta_abs)
                    y_qty = int(y_budget / y_px)
                    x_qty = int((y_budget * beta_abs) / x_px)
                else:
                    unit_cost = y_px + beta_abs * x_px
                    y_qty = int(pair_budget / unit_cost) if unit_cost > Decimal("0") else 0
                    x_qty = int(Decimal(y_qty) * beta_abs)

                # Enforce short-leg borrow quantity limit if provided
                if direction == 1 and assessment.max_short_qty_x is not None:
                    if x_qty > assessment.max_short_qty_x:
                        scale = Decimal(assessment.max_short_qty_x) / Decimal(max(1, x_qty))
                        x_qty = assessment.max_short_qty_x
                        y_qty = int(Decimal(y_qty) * scale)
                elif (
                    direction == -1
                    and assessment.max_short_qty_y is not None
                    and y_qty > assessment.max_short_qty_y
                ):
                    scale = Decimal(assessment.max_short_qty_y) / Decimal(max(1, y_qty))
                    y_qty = assessment.max_short_qty_y
                    x_qty = int(Decimal(x_qty) * scale)

                if y_qty < 1 or x_qty < 1:
                    continue

                # Check gross and net exposure caps before admitting trade
                cur_gross, cur_net = _current_exposures(day_prices)
                y_val = y_px * Decimal(y_qty)
                x_val = x_px * Decimal(x_qty)
                new_gross = cur_gross + y_val + x_val
                new_net = cur_net + ((y_val - x_val) if direction == 1 else (x_val - y_val))

                if new_gross > cur_equity * backtest_cfg.max_gross_exposure_ratio:
                    signals_log.append(
                        SpreadSignal(
                            signal_id=f"{sig.signal_id}_cap",
                            pair_id=sig.pair_id,
                            fit_id=sig.fit_id,
                            trade_date=sig.trade_date,
                            observation_time_utc=sig.observation_time_utc,
                            y_price_inr=sig.y_price_inr,
                            x_price_inr=sig.x_price_inr,
                            spread_value=sig.spread_value,
                            zscore=sig.zscore,
                            action=SignalAction.BLOCKED_EXPOSURE_CAP,
                            position_direction=0,
                            reason="GROSS_EXPOSURE_CAP_EXCEEDED",
                            execution_mode=execution_mode,
                        )
                    )
                    continue

                if abs(new_net) > cur_equity * backtest_cfg.max_net_exposure_ratio:
                    # Rescale x_qty slightly toward dollar neutrality if beta-weighted net exceeds cap
                    # while preserving conservative cap check
                    signals_log.append(
                        SpreadSignal(
                            signal_id=f"{sig.signal_id}_netcap",
                            pair_id=sig.pair_id,
                            fit_id=sig.fit_id,
                            trade_date=sig.trade_date,
                            observation_time_utc=sig.observation_time_utc,
                            y_price_inr=sig.y_price_inr,
                            x_price_inr=sig.x_price_inr,
                            spread_value=sig.spread_value,
                            zscore=sig.zscore,
                            action=SignalAction.BLOCKED_EXPOSURE_CAP,
                            position_direction=0,
                            reason="NET_EXPOSURE_CAP_EXCEEDED",
                            execution_mode=execution_mode,
                        )
                    )
                    continue

                signals_log.append(sig)
                open_positions[fit.pair_id] = _OpenPosition(
                    pair_id=fit.pair_id,
                    fit=fit,
                    feasibility=assessment,
                    direction=direction,
                    entry_date=td,
                    y_qty=y_qty,
                    x_qty=x_qty,
                    y_entry_inr=y_px,
                    x_entry_inr=x_px,
                )

        # 3. Record end-of-day mark-to-market equity and exposures
        gross_exp, net_exp = _current_exposures(day_prices)
        eq = _q_inr(capital + realized_net_pnl + _unrealized_pnl(day_prices))
        if eq > Decimal("0"):
            max_gross_exp_ratio = max(max_gross_exp_ratio, float(gross_exp / eq))
            max_net_exp_ratio = max(max_net_exp_ratio, float(abs(net_exp) / eq))

        ret = float((eq - prev_equity) / prev_equity) if prev_equity > Decimal("0") else 0.0
        daily_equity.append(eq)
        daily_returns.append(ret)
        prev_equity = eq

    # Exact ledger reconciliation check
    sum_gross = sum((t.gross_pnl_inr for t in completed_trades), Decimal("0.00"))
    sum_costs = sum((t.costs.total_cost_inr for t in completed_trades), Decimal("0.00"))
    sum_net = sum((t.net_pnl_inr for t in completed_trades), Decimal("0.00"))
    if (
        sum_gross != realized_gross_pnl
        or sum_costs != realized_costs
        or sum_net != realized_net_pnl
    ):
        raise StatArbError(
            ErrorCode.RECONCILIATION_FAILED,
            "Trade ledger totals failed to reconcile with realized PnL",
            fold_index=fold_index,
        )
    if _q_inr(realized_gross_pnl - realized_costs) != realized_net_pnl:
        raise StatArbError(
            ErrorCode.RECONCILIATION_FAILED,
            "net_pnl != gross_pnl - total_costs",
            fold_index=fold_index,
        )

    wins = sum(1 for t in completed_trades if t.net_pnl_inr > Decimal("0"))
    win_rate = round(wins / float(len(completed_trades)), 4) if completed_trades else None
    avg_hold = (
        round(sum(t.holding_days for t in completed_trades) / float(len(completed_trades)), 2)
        if completed_trades
        else None
    )
    gross_ret_pct = round(float(realized_gross_pnl / capital) * 100.0, 4)
    net_ret_pct = round(float(realized_net_pnl / capital) * 100.0, 4)
    contains_hypothetical = any(t.is_hypothetical for t in completed_trades) or any(
        a.is_hypothetical and a.is_tradable for a in feasibility_by_pair.values()
    )

    metrics = FoldMetrics(
        fold_id=f"fold_{fold_index:02d}_{train_end.isoformat()}",
        fold_index=fold_index,
        train_start=train_start,
        train_end=train_end,
        test_start=test_start,
        test_end=test_end,
        universe_size=universe_size,
        candidate_pairs_tested=len(candidates),
        selected_pairs=tuple(f.pair_id for f in selected_fits),
        feasible_pairs=tuple(f.pair_id for f in feasible_fits),
        infeasible_pairs=infeasible_pairs,
        trades_executed=len(completed_trades),
        gross_pnl_inr=realized_gross_pnl,
        total_costs_inr=realized_costs,
        net_pnl_inr=realized_net_pnl,
        gross_return_pct=gross_ret_pct,
        net_return_pct=net_ret_pct,
        annualized_sharpe_net=_compute_annualized_sharpe(daily_returns),
        max_drawdown_pct=_compute_max_drawdown_pct(daily_equity),
        max_gross_exposure_ratio=round(max_gross_exp_ratio, 4),
        max_net_exposure_ratio=round(max_net_exp_ratio, 4),
        win_rate=win_rate,
        avg_holding_days=avg_hold,
        contains_hypothetical_shorts=contains_hypothetical,
        warnings=tuple(fold_warnings),
    )

    return FoldBacktestResult(
        metrics=metrics,
        trades=tuple(completed_trades),
        signals=tuple(signals_log),
        daily_dates=tuple(test_dates),
        daily_returns=tuple(daily_returns),
        daily_equity_inr=tuple(daily_equity),
        feasibility_by_pair=feasibility_by_pair,
    )
