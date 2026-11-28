"""Unit tests for M4 conservative borrow availability, Indian equity costs, and exposure caps."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from stat_arb.config import BacktestConfig, BorrowPolicy, TradingCostConfig
from stat_arb.domain.contracts import (
    BorrowAvailabilityRecord,
    CointegrationFit,
    ExecutionFeasibility,
    HedgeRatio,
)
from stat_arb.services.borrow_costs import assess_pair_feasibility, compute_round_trip_costs

pytestmark = pytest.mark.unit


def _sample_fit(spread_std: str = "45.000000") -> CointegrationFit:
    return CointegrationFit(
        fit_id="fit_sample",
        pair_id="A__B",
        train_start=date(2024, 4, 1),
        train_end=date(2024, 12, 31),
        hedge_ratio=HedgeRatio(
            pair_id="A__B",
            train_start=date(2024, 4, 1),
            train_end=date(2024, 12, 31),
            beta=Decimal("1.000000"),
            intercept=Decimal("0.000000"),
            beta_std_error=Decimal("0.010000"),
            r_squared=0.95,
            use_log_prices=False,
            observations=180,
        ),
        eg_test_stat=-4.8,
        eg_pvalue=0.001,
        adf_test_stat=-4.9,
        adf_pvalue=0.0005,
        adjusted_pvalue=0.005,
        multiple_testing_method="benjamini_hochberg",
        num_hypotheses_tested=5,
        half_life_days=8.0,
        spread_mean=Decimal("0.000000"),
        spread_std=Decimal(spread_std),
        selected=True,
        rejection_reasons=(),
    )


def _borrow_rec(
    available: bool | None = True,
    fee_bps: str | None = "250.0",
    slbm: bool | None = True,
    max_qty: int | None = 50000,
) -> BorrowAvailabilityRecord:
    ts = datetime(2024, 12, 31, 3, 15, tzinfo=timezone.utc)
    return BorrowAvailabilityRecord(
        instrument_id="NSE_EQ:1",
        effective_date=date(2024, 12, 31),
        slbm_eligible=slbm,
        borrow_available=available,
        borrow_fee_bps_annual=Decimal(fee_bps) if fee_bps is not None else None,
        max_short_qty=max_qty,
        recall_risk="LOW" if available else "UNKNOWN",
        source="fixture",
        observation_time_utc=ts,
        ingestion_time_utc=ts,
    )


def test_missing_borrow_blocks_in_strict_mode_and_flags_in_hypothetical_mode() -> None:
    fit = _sample_fit()
    cost_cfg = TradingCostConfig()
    missing_y = _borrow_rec(available=None, fee_bps=None, slbm=None, max_qty=None)
    ok_x = _borrow_rec(available=True, fee_bps="220.0")

    strict_res = assess_pair_feasibility(
        fit,
        missing_y,
        ok_x,
        Decimal("1000"),
        Decimal("1000"),
        BacktestConfig(borrow_policy=BorrowPolicy.STRICT_BLOCK),
        cost_cfg,
    )
    assert strict_res.feasibility == ExecutionFeasibility.INFEASIBLE_MISSING_BORROW
    assert not strict_res.is_tradable
    assert not strict_res.is_hypothetical

    hyp_res = assess_pair_feasibility(
        fit,
        missing_y,
        ok_x,
        Decimal("1000"),
        Decimal("1000"),
        BacktestConfig(borrow_policy=BorrowPolicy.FLAG_HYPOTHETICAL),
        cost_cfg,
    )
    assert hyp_res.feasibility == ExecutionFeasibility.HYPOTHETICAL_SHORT_UNVERIFIED
    assert hyp_res.is_tradable
    assert hyp_res.is_hypothetical
    assert "HYPOTHETICAL_SHORT_UNVERIFIED" in hyp_res.warnings


def test_excessive_borrow_and_unavailable_borrow_flagged_infeasible() -> None:
    fit = _sample_fit()
    cost_cfg = TradingCostConfig(max_feasible_borrow_bps_annual=Decimal("1200.0"))
    cfg = BacktestConfig()

    unavail = assess_pair_feasibility(
        fit,
        _borrow_rec(available=False, fee_bps="200.0"),
        _borrow_rec(),
        Decimal("1000"),
        Decimal("1000"),
        cfg,
        cost_cfg,
    )
    assert unavail.feasibility == ExecutionFeasibility.INFEASIBLE_BORROW_UNAVAILABLE
    assert not unavail.is_tradable

    expensive = assess_pair_feasibility(
        fit,
        _borrow_rec(available=True, fee_bps="1800.0"),
        _borrow_rec(),
        Decimal("1000"),
        Decimal("1000"),
        cfg,
        cost_cfg,
    )
    assert expensive.feasibility == ExecutionFeasibility.INFEASIBLE_BORROW_COST_EXCESSIVE
    assert not expensive.is_tradable

    tiny_edge = assess_pair_feasibility(
        _sample_fit(spread_std="1.000000"),
        _borrow_rec(),
        _borrow_rec(),
        Decimal("2000"),
        Decimal("2000"),
        cfg,
        cost_cfg,
    )
    assert tiny_edge.feasibility == ExecutionFeasibility.INFEASIBLE_NEGATIVE_NET_EDGE
    assert not tiny_edge.is_tradable


def test_round_trip_indian_equity_cost_breakdown_exact_decimal_sum() -> None:
    costs = compute_round_trip_costs(
        direction=1,
        y_qty=100,
        x_qty=125,
        y_entry_inr=Decimal("1500.00"),
        x_entry_inr=Decimal("1200.00"),
        y_exit_inr=Decimal("1540.00"),
        x_exit_inr=Decimal("1190.00"),
        holding_days=10,
        short_borrow_bps_annual=Decimal("250.0"),
        cost_cfg=TradingCostConfig(),
    )
    component_sum = (
        costs.brokerage_inr
        + costs.stt_inr
        + costs.exchange_txn_inr
        + costs.sebi_fee_inr
        + costs.stamp_duty_inr
        + costs.gst_inr
        + costs.slippage_inr
        + costs.borrow_carry_inr
    )
    assert costs.total_cost_inr == component_sum
    assert costs.stt_inr > Decimal("0")
    assert costs.brokerage_inr > Decimal("0")
    assert costs.gst_inr > Decimal("0")
    assert costs.slippage_inr > Decimal("0")
    assert costs.borrow_carry_inr > Decimal("0")
