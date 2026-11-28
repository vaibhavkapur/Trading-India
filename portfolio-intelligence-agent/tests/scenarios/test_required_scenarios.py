"""Project-specific required acceptance scenario tests (plan.md Section 5)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
from portfolio_intel.config import Settings
from portfolio_intel.domain.models import ConfidenceLevel, CoverageStatus
from portfolio_intel.errors import ErrorCode
from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = PROJECT_ROOT / "fixtures"


def _service() -> PortfolioIntelligenceService:
    return PortfolioIntelligenceService(
        settings=Settings(fixture_dir=FIXTURE_DIR),
        adapter=FixturePortfolioAdapter(FIXTURE_DIR),
    )


def test_scenario_1_duplicate_holding_identifiers_do_not_double_count() -> None:
    svc = _service()
    baseline = svc.generate_report(scenario="baseline").exposure
    dup_rep = svc.generate_report(scenario="duplicate_ids")
    dup = dup_rep.exposure

    # Totals and per-ISIN quantities must match baseline exactly (zero double counting)
    assert dup.total_free_equity_inr == baseline.total_free_equity_inr
    assert dup.total_pledged_equity_inr == baseline.total_pledged_equity_inr
    assert dup.total_equity_holdings_inr == baseline.total_equity_holdings_inr

    by_isin_base = {h.isin: h.total_quantity for h in baseline.holdings}
    by_isin_dup = {h.isin: h.total_quantity for h in dup.holdings}
    assert by_isin_dup == by_isin_base

    # Two duplicate rows in Zerodha (same holding_id + same-account BSE mirror) must be flagged
    dup_gaps = [g for g in dup.data_gaps if g.code == ErrorCode.DUPLICATE_HOLDING_ID]
    assert len(dup_gaps) == 2
    assert dup_rep.explanation.grounded_verified is True


def test_scenario_2_missing_cost_basis_cannot_become_zero() -> None:
    svc = _service()
    rep = svc.generate_report(scenario="missing_cost_basis")
    exp = rep.exposure

    holdings_by_isin = {h.isin: h for h in exp.holdings}
    synphar = holdings_by_isin["INE904SYN010"]  # completely missing cost basis
    syntech = holdings_by_isin["INE902SYN014"]  # partially missing cost basis (Upstox null)
    synenrg = holdings_by_isin["INE903SYN012"]  # stale quote (60 min old)

    # Missing cost basis MUST remain None — never coerced to Decimal("0")
    assert synphar.weighted_average_cost_inr is None
    assert synphar.total_cost_basis_inr is None
    assert synphar.unrealized_pnl_inr is None
    assert synphar.cost_basis_complete is False

    assert syntech.weighted_average_cost_inr is None
    assert syntech.total_cost_basis_inr is None
    assert syntech.unrealized_pnl_inr is None
    assert syntech.cost_basis_complete is False

    # Portfolio P&L excludes unknown-cost lots instead of pretending their cost is 0
    assert exp.pnl_summary.known_cost_basis_inr == Decimal("703500.00")
    assert exp.pnl_summary.known_unrealized_pnl_inr == Decimal("82500.00")
    assert exp.pnl_summary.holdings_with_missing_cost == 1
    assert exp.pnl_summary.holdings_with_partial_cost == 1
    assert set(exp.pnl_summary.missing_cost_basis_isins) == {"INE902SYN014", "INE904SYN010"}

    # Stale quote flagged with LOW confidence and STALE_QUOTE gap
    assert synenrg.valuation.stale is True
    assert synenrg.valuation.confidence == ConfidenceLevel.LOW
    assert any(g.code == ErrorCode.STALE_QUOTE for g in exp.data_gaps)
    assert any(g.code == ErrorCode.MISSING_COST_BASIS for g in exp.data_gaps)
    assert rep.explanation.grounded_verified is True


def test_scenario_3_cash_and_pledged_holdings_distinguished() -> None:
    svc = _service()
    exp = svc.generate_report(scenario="baseline").exposure

    assert exp.total_free_equity_inr == Decimal("810000.00")
    assert exp.total_pledged_equity_inr == Decimal("130000.00")
    assert exp.total_equity_holdings_inr == Decimal("940000.00")
    assert exp.total_available_cash_inr == Decimal("250000.00")
    assert exp.total_utilized_margin_inr == Decimal("215000.00")
    assert exp.total_cash_and_equity_inr == Decimal("1190000.00")
    # Derivatives are strictly separated from cash and equity totals
    assert exp.total_derivatives_gross_notional_inr == Decimal("1209000.00")
    assert exp.total_derivatives_net_notional_inr == Decimal("1191000.00")

    bucket_keys = {b.key: b.market_value_inr for b in exp.allocation_by_asset_bucket}
    assert bucket_keys["EQUITY_FREE"] == Decimal("810000.00")
    assert bucket_keys["EQUITY_PLEDGED"] == Decimal("130000.00")
    assert bucket_keys["CASH"] == Decimal("250000.00")


def test_scenario_4_exposure_matches_hand_calculated_fixtures() -> None:
    svc = _service()
    expected = json.loads((FIXTURE_DIR / "expected" / "baseline.json").read_text(encoding="utf-8"))[
        "hand_calculated_totals"
    ]
    rep = svc.generate_report(scenario="baseline")
    exp = rep.exposure

    assert exp.coverage_status.value == expected["coverage_status"]
    assert exp.expected_accounts == expected["expected_accounts"]
    assert exp.available_accounts == expected["available_accounts"]
    assert str(exp.total_free_equity_inr) == expected["total_free_equity_inr"]
    assert str(exp.total_pledged_equity_inr) == expected["total_pledged_equity_inr"]
    assert str(exp.total_equity_holdings_inr) == expected["total_equity_holdings_inr"]
    assert str(exp.total_available_cash_inr) == expected["total_available_cash_inr"]
    assert str(exp.total_cash_and_equity_inr) == expected["total_cash_and_equity_inr"]
    assert str(exp.pnl_summary.known_cost_basis_inr) == expected["known_cost_basis_inr"]
    assert str(exp.pnl_summary.known_unrealized_pnl_inr) == expected["known_unrealized_pnl_inr"]
    assert str(exp.pnl_summary.known_unrealized_pnl_pct) == expected["known_unrealized_pnl_pct"]
    assert exp.concentration.top_1_isin == expected["top_1_isin"]
    assert str(exp.concentration.top_1_weight_pct) == expected["top_1_weight_pct"]
    assert [o.isin for o in exp.holdings_overlap] == expected["overlap_isins"]

    for isin, exp_row in expected["holdings_by_isin"].items():
        actual = next(h for h in exp.holdings if h.isin == isin)
        assert str(actual.free_quantity) == exp_row["free_quantity"]
        assert str(actual.pledged_quantity) == exp_row["pledged_quantity"]
        assert str(actual.total_quantity) == exp_row["total_quantity"]
        assert str(actual.valuation.market_value_inr) == exp_row["market_value_inr"]
        assert str(actual.total_cost_basis_inr) == exp_row["total_cost_basis_inr"]
        assert str(actual.weighted_average_cost_inr) == exp_row["weighted_average_cost_inr"]
        assert str(actual.unrealized_pnl_inr) == exp_row["unrealized_pnl_inr"]
        assert list(actual.accounts) == exp_row["accounts"]

    assert rep.explanation.grounded_verified is True


def test_scenario_5_unavailable_broker_marked_partial() -> None:
    svc = _service()
    rep = svc.generate_report(scenario="unavailable_broker")
    exp = rep.exposure

    assert exp.coverage_status == CoverageStatus.PARTIAL
    assert exp.expected_accounts == 4
    assert exp.available_accounts == 3
    assert exp.unavailable_accounts == ("dhan:dh-demo",)

    # Exact 3-broker totals (baseline minus Dhan: 50 SYNBANK = 80k, 200 SYNETF5 = 50k, cash = 50k)
    assert exp.total_equity_holdings_inr == Decimal("810000.00")
    assert exp.total_available_cash_inr == Decimal("200000.00")
    assert any(g.code == ErrorCode.BROKER_UNAVAILABLE for g in exp.data_gaps)
    assert rep.explanation.coverage_status == CoverageStatus.PARTIAL
    assert "PARTIAL" in rep.explanation.headline
    assert rep.explanation.grounded_verified is True
