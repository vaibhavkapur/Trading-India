"""M4 — Conservative Indian equity short-availability and transaction cost model.

Key guarantees:
- Exact ``Decimal`` INR arithmetic for all statutory, brokerage, slippage, and borrow carry costs.
- Missing borrow assumptions (``None`` record, ``borrow_available is None``, or
  ``borrow_fee_bps_annual is None``) NEVER default silently to free/available shorting:
  * Under ``BorrowPolicy.STRICT_BLOCK``: blocks short simulation and marks pair INFEASIBLE.
  * Under ``BorrowPolicy.FLAG_HYPOTHETICAL``: permits hypothetical simulation ONLY with
    explicit ``ExecutionFeasibility.HYPOTHETICAL_SHORT_UNVERIFIED`` flags and warnings.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Tuple

from stat_arb.config import BacktestConfig, BorrowPolicy, TradingCostConfig
from stat_arb.domain.contracts import (
    BorrowAvailabilityRecord,
    CointegrationFit,
    CostBreakdown,
    ExecutionFeasibility,
)

_PAISA = Decimal("0.01")
_BPS_DIV = Decimal("10000")
_DAYS_PER_YEAR = Decimal("365")


def _q_inr(value: Decimal) -> Decimal:
    return value.quantize(_PAISA, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class PairFeasibilityAssessment:
    pair_id: str
    feasibility: ExecutionFeasibility
    is_tradable: bool
    is_hypothetical: bool
    effective_y_borrow_bps: Optional[Decimal]
    effective_x_borrow_bps: Optional[Decimal]
    max_short_qty_y: Optional[int]
    max_short_qty_x: Optional[int]
    expected_round_trip_cost_bps: Decimal
    expected_gross_edge_bps: Decimal
    expected_net_edge_bps: Decimal
    warnings: Tuple[str, ...]
    reason: str


def assess_pair_feasibility(
    fit: CointegrationFit,
    y_borrow: Optional[BorrowAvailabilityRecord],
    x_borrow: Optional[BorrowAvailabilityRecord],
    y_ref_price_inr: Decimal,
    x_ref_price_inr: Decimal,
    backtest_cfg: BacktestConfig,
    cost_cfg: TradingCostConfig,
) -> PairFeasibilityAssessment:
    """Conservatively evaluate whether a selected cointegrated pair is feasible to short/trade."""
    # Estimate conservative round-trip statutory + slippage bps on total gross notional
    # Per leg (entry + exit = 2 trades per leg, one buy + one sell):
    # Buy leg charges: brokerage + stt_buy + exch + sebi + stamp + gst*(brok+exch+sebi) + slippage
    # Sell leg charges: brokerage + stt_sell + exch + sebi + gst*(brok+exch+sebi) + slippage
    taxable_leg = cost_cfg.brokerage_bps + cost_cfg.exchange_txn_bps + cost_cfg.sebi_fee_bps
    gst_leg = taxable_leg * cost_cfg.gst_rate
    buy_leg_bps = (
        cost_cfg.brokerage_bps
        + cost_cfg.stt_buy_bps
        + cost_cfg.exchange_txn_bps
        + cost_cfg.sebi_fee_bps
        + cost_cfg.stamp_duty_buy_bps
        + gst_leg
        + cost_cfg.slippage_bps
    )
    sell_leg_bps = (
        cost_cfg.brokerage_bps
        + cost_cfg.stt_sell_bps
        + cost_cfg.exchange_txn_bps
        + cost_cfg.sebi_fee_bps
        + gst_leg
        + cost_cfg.slippage_bps
    )
    # Round-trip on both legs => each leg executes 1 buy + 1 sell, so total cost / gross notional = buy_leg + sell_leg
    rt_txn_bps = buy_leg_bps + sell_leg_bps

    # Estimate expected gross reversion move (entry_z -> exit_z) as bps of gross notional
    beta_abs = abs(fit.hedge_ratio.beta)
    unit_notional = y_ref_price_inr + beta_abs * x_ref_price_inr
    z_reversion = Decimal(str(backtest_cfg.entry_zscore - backtest_cfg.exit_zscore))
    if fit.hedge_ratio.use_log_prices:
        expected_gross_bps = (z_reversion * fit.spread_std * _BPS_DIV / Decimal("2")).quantize(
            _PAISA, rounding=ROUND_HALF_UP
        )
    elif unit_notional > Decimal("0"):
        expected_gross_bps = ((z_reversion * fit.spread_std / unit_notional) * _BPS_DIV).quantize(
            _PAISA, rounding=ROUND_HALF_UP
        )
    else:
        expected_gross_bps = Decimal("0.00")

    expected_hold_days = Decimal(str(round(fit.half_life_days or 10.0, 2)))

    if not backtest_cfg.allow_short_selling:
        return PairFeasibilityAssessment(
            pair_id=fit.pair_id,
            feasibility=ExecutionFeasibility.INFEASIBLE_BORROW_UNAVAILABLE,
            is_tradable=False,
            is_hypothetical=False,
            effective_y_borrow_bps=None,
            effective_x_borrow_bps=None,
            max_short_qty_y=0,
            max_short_qty_x=0,
            expected_round_trip_cost_bps=rt_txn_bps.quantize(_PAISA),
            expected_gross_edge_bps=expected_gross_bps,
            expected_net_edge_bps=(expected_gross_bps - rt_txn_bps).quantize(_PAISA),
            warnings=("SHORT_SELLING_DISABLED",),
            reason="Short selling disabled in BacktestConfig",
        )

    missing_legs = []
    unavailable_legs = []
    for leg_name, rec in (("Y", y_borrow), ("X", x_borrow)):
        if rec is None or rec.borrow_available is None or rec.borrow_fee_bps_annual is None:
            missing_legs.append(leg_name)
        elif (
            rec.borrow_available is False
            or rec.slbm_eligible is False
            or (rec.max_short_qty is not None and rec.max_short_qty <= 0)
        ):
            unavailable_legs.append(leg_name)

    if unavailable_legs:
        return PairFeasibilityAssessment(
            pair_id=fit.pair_id,
            feasibility=ExecutionFeasibility.INFEASIBLE_BORROW_UNAVAILABLE,
            is_tradable=False,
            is_hypothetical=False,
            effective_y_borrow_bps=y_borrow.borrow_fee_bps_annual if y_borrow else None,
            effective_x_borrow_bps=x_borrow.borrow_fee_bps_annual if x_borrow else None,
            max_short_qty_y=y_borrow.max_short_qty if y_borrow else None,
            max_short_qty_x=x_borrow.max_short_qty if x_borrow else None,
            expected_round_trip_cost_bps=rt_txn_bps.quantize(_PAISA),
            expected_gross_edge_bps=expected_gross_bps,
            expected_net_edge_bps=(expected_gross_bps - rt_txn_bps).quantize(_PAISA),
            warnings=(f"BORROW_UNAVAILABLE_LEGS:{','.join(unavailable_legs)}",),
            reason=f"SLBM short borrow unavailable for leg(s): {', '.join(unavailable_legs)}",
        )

    is_hypothetical = False
    warnings: list[str] = []

    if missing_legs:
        if backtest_cfg.borrow_policy == BorrowPolicy.STRICT_BLOCK:
            return PairFeasibilityAssessment(
                pair_id=fit.pair_id,
                feasibility=ExecutionFeasibility.INFEASIBLE_MISSING_BORROW,
                is_tradable=False,
                is_hypothetical=False,
                effective_y_borrow_bps=y_borrow.borrow_fee_bps_annual if y_borrow else None,
                effective_x_borrow_bps=x_borrow.borrow_fee_bps_annual if x_borrow else None,
                max_short_qty_y=y_borrow.max_short_qty if y_borrow else None,
                max_short_qty_x=x_borrow.max_short_qty if x_borrow else None,
                expected_round_trip_cost_bps=rt_txn_bps.quantize(_PAISA),
                expected_gross_edge_bps=expected_gross_bps,
                expected_net_edge_bps=(expected_gross_bps - rt_txn_bps).quantize(_PAISA),
                warnings=(f"MISSING_BORROW_ASSUMPTION:{','.join(missing_legs)}",),
                reason=f"Blocked under strict_block policy: missing borrow assumption for leg(s) {', '.join(missing_legs)}",
            )
        # BorrowPolicy.FLAG_HYPOTHETICAL
        is_hypothetical = True
        warnings.append("HYPOTHETICAL_SHORT_UNVERIFIED")
        warnings.append(f"MISSING_BORROW_ASSUMPTION:{','.join(missing_legs)}")

    eff_y_bps = (
        y_borrow.borrow_fee_bps_annual
        if (y_borrow is not None and y_borrow.borrow_fee_bps_annual is not None)
        else cost_cfg.default_hypothetical_borrow_bps_annual
    )
    eff_x_bps = (
        x_borrow.borrow_fee_bps_annual
        if (x_borrow is not None and x_borrow.borrow_fee_bps_annual is not None)
        else cost_cfg.default_hypothetical_borrow_bps_annual
    )

    max_fee = max(eff_y_bps, eff_x_bps)
    # Borrow applies to ~half of gross notional (the short leg) over expected holding period
    expected_borrow_bps = max_fee * Decimal("0.5") * expected_hold_days / _DAYS_PER_YEAR
    total_expected_cost_bps = (rt_txn_bps + expected_borrow_bps).quantize(
        _PAISA, rounding=ROUND_HALF_UP
    )
    expected_net_edge_bps = (expected_gross_bps - total_expected_cost_bps).quantize(
        _PAISA, rounding=ROUND_HALF_UP
    )

    if max_fee > cost_cfg.max_feasible_borrow_bps_annual:
        return PairFeasibilityAssessment(
            pair_id=fit.pair_id,
            feasibility=ExecutionFeasibility.INFEASIBLE_BORROW_COST_EXCESSIVE,
            is_tradable=False,
            is_hypothetical=is_hypothetical,
            effective_y_borrow_bps=eff_y_bps,
            effective_x_borrow_bps=eff_x_bps,
            max_short_qty_y=y_borrow.max_short_qty if y_borrow else None,
            max_short_qty_x=x_borrow.max_short_qty if x_borrow else None,
            expected_round_trip_cost_bps=total_expected_cost_bps,
            expected_gross_edge_bps=expected_gross_bps,
            expected_net_edge_bps=expected_net_edge_bps,
            warnings=tuple([*warnings, "BORROW_COST_EXCEEDS_CAP"]),
            reason=f"Annual borrow fee {max_fee} bps exceeds cap {cost_cfg.max_feasible_borrow_bps_annual} bps",
        )

    if expected_net_edge_bps < backtest_cfg.min_expected_net_edge_bps:
        return PairFeasibilityAssessment(
            pair_id=fit.pair_id,
            feasibility=ExecutionFeasibility.INFEASIBLE_NEGATIVE_NET_EDGE,
            is_tradable=False,
            is_hypothetical=is_hypothetical,
            effective_y_borrow_bps=eff_y_bps,
            effective_x_borrow_bps=eff_x_bps,
            max_short_qty_y=y_borrow.max_short_qty if y_borrow else None,
            max_short_qty_x=x_borrow.max_short_qty if x_borrow else None,
            expected_round_trip_cost_bps=total_expected_cost_bps,
            expected_gross_edge_bps=expected_gross_bps,
            expected_net_edge_bps=expected_net_edge_bps,
            warnings=tuple([*warnings, "EXPECTED_NET_EDGE_BELOW_THRESHOLD"]),
            reason=(
                f"Expected net edge {expected_net_edge_bps} bps < minimum "
                f"{backtest_cfg.min_expected_net_edge_bps} bps after costs ({total_expected_cost_bps} bps)"
            ),
        )

    feasibility = (
        ExecutionFeasibility.HYPOTHETICAL_SHORT_UNVERIFIED
        if is_hypothetical
        else ExecutionFeasibility.FEASIBLE
    )
    return PairFeasibilityAssessment(
        pair_id=fit.pair_id,
        feasibility=feasibility,
        is_tradable=True,
        is_hypothetical=is_hypothetical,
        effective_y_borrow_bps=eff_y_bps,
        effective_x_borrow_bps=eff_x_bps,
        max_short_qty_y=y_borrow.max_short_qty if y_borrow else None,
        max_short_qty_x=x_borrow.max_short_qty if x_borrow else None,
        expected_round_trip_cost_bps=total_expected_cost_bps,
        expected_gross_edge_bps=expected_gross_bps,
        expected_net_edge_bps=expected_net_edge_bps,
        warnings=tuple(warnings),
        reason="Hypothetical short permitted with explicit unverified flag"
        if is_hypothetical
        else "Feasible under conservative borrow and transaction cost assumptions",
    )


def compute_round_trip_costs(
    direction: int,
    y_qty: int,
    x_qty: int,
    y_entry_inr: Decimal,
    x_entry_inr: Decimal,
    y_exit_inr: Decimal,
    x_exit_inr: Decimal,
    holding_days: int,
    short_borrow_bps_annual: Decimal,
    cost_cfg: TradingCostConfig,
) -> CostBreakdown:
    """Compute exact INR statutory, brokerage, slippage, and SLBM borrow costs for a pair round-trip.

    direction == +1: entry buys Y, sells X; exit sells Y, buys X.
    direction == -1: entry sells Y, buys X; exit buys Y, sells X.
    """
    y_entry_val = y_entry_inr * Decimal(y_qty)
    x_entry_val = x_entry_inr * Decimal(x_qty)
    y_exit_val = y_exit_inr * Decimal(y_qty)
    x_exit_val = x_exit_inr * Decimal(x_qty)

    if direction == 1:
        buy_turnover = y_entry_val + x_exit_val
        sell_turnover = x_entry_val + y_exit_val
        short_notional = x_entry_val
    else:
        buy_turnover = x_entry_val + y_exit_val
        sell_turnover = y_entry_val + x_exit_val
        short_notional = y_entry_val

    total_turnover = buy_turnover + sell_turnover

    brokerage = _q_inr(total_turnover * cost_cfg.brokerage_bps / _BPS_DIV)
    stt = _q_inr(
        (buy_turnover * cost_cfg.stt_buy_bps + sell_turnover * cost_cfg.stt_sell_bps) / _BPS_DIV
    )
    exchange_txn = _q_inr(total_turnover * cost_cfg.exchange_txn_bps / _BPS_DIV)
    sebi_fee = _q_inr(total_turnover * cost_cfg.sebi_fee_bps / _BPS_DIV)
    stamp_duty = _q_inr(buy_turnover * cost_cfg.stamp_duty_buy_bps / _BPS_DIV)
    gst = _q_inr((brokerage + exchange_txn + sebi_fee) * cost_cfg.gst_rate)
    slippage = _q_inr(total_turnover * cost_cfg.slippage_bps / _BPS_DIV)

    effective_days = max(1, holding_days)
    borrow_carry = _q_inr(
        short_notional
        * (short_borrow_bps_annual / _BPS_DIV)
        * (Decimal(effective_days) / _DAYS_PER_YEAR)
    )

    total_cost = _q_inr(
        brokerage + stt + exchange_txn + sebi_fee + stamp_duty + gst + slippage + borrow_carry
    )

    return CostBreakdown(
        brokerage_inr=brokerage,
        stt_inr=stt,
        exchange_txn_inr=exchange_txn,
        sebi_fee_inr=sebi_fee,
        stamp_duty_inr=stamp_duty,
        gst_inr=gst,
        slippage_inr=slippage,
        borrow_carry_inr=borrow_carry,
        total_cost_inr=total_cost,
    )
