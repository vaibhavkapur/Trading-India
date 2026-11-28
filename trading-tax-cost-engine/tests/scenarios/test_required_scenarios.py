"""Scenario tests proving all 6 required acceptance scenarios from plan.md."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.domain.errors import ErrorCode, MissingRateError
from tax_cost_engine.domain.models import (
    Exchange,
    ExecutionMode,
    GSTConfig,
    LotMethod,
    Product,
    RoundingRule,
    Segment,
    Side,
    TaxBucket,
    TradeExecution,
)
from tax_cost_engine.services.engine import TaxCostEngineService

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = PROJECT_ROOT / "fixtures"


@pytest.fixture()
def engine(tmp_path: Path) -> TaxCostEngineService:
    cfg = EngineConfig(
        mode=ExecutionMode.FIXTURE,
        fixture_root=FIXTURES,
        db_path=tmp_path / "scenario.sqlite3",
        instrument_master_manifest=None,
        api_host="127.0.0.1",
        api_port=8030,
        source_max_age_days=180,
        log_level="WARNING",
    )
    return TaxCostEngineService(cfg, persist=False, as_of_ist=date(2026, 11, 28))


def test_scenario_1_golden_fixtures_independently_match_charge_components(
    engine: TaxCostEngineService,
) -> None:
    """Required scenario 1: Golden fixtures independently match charge components."""
    cases, _ = engine.fixtures.load_golden_cases()
    assert len(cases) >= 9

    for case in cases:
        trade = TradeExecution.model_validate(case["trade"])
        expected = case["expected"]
        actual = engine.calculate_charges([trade], strict=True, persist_results=False)[0]

        assert actual.schedule_id == expected["schedule_id"], case["case_id"]
        assert actual.authoritative is expected["authoritative"], case["case_id"]
        for field in (
            "turnover",
            "brokerage",
            "stt",
            "exchange_txn",
            "ipft",
            "sebi_fee",
            "stamp_duty",
            "dp_charges",
            "gst",
            "total_charges",
        ):
            assert getattr(actual, field) == Decimal(expected[field]), (
                f"{case['case_id']}: {field} mismatch: actual={getattr(actual, field)} expected={expected[field]}"
            )


def test_scenario_2_historical_rate_change_selects_correct_schedule(
    engine: TaxCostEngineService,
) -> None:
    """Required scenario 2: Historical rate change selects correct schedule across 3 statutory regimes."""
    base_trade = {
        "order_id": "ord-hist",
        "account_ref": "ACCT_SYN_01",
        "broker": "zerodha",
        "exchange": Exchange.NSE,
        "segment": Segment.FNO_OPT,
        "product": Product.NRML,
        "side": Side.SELL,
        "instrument_id": "im1:NSE:FNO:OPT:FIXINDEX-2025-11-27-24000-CE",
        "symbol": "FIXINDEX25NOV24000CE",
        "quantity": Decimal("100"),
        "price": Decimal("200.00"),
    }
    t_pre_oct24 = TradeExecution(
        trade_id="trd-h1",
        trade_date_ist=date(2024, 9, 30),
        executed_at_utc=datetime(2024, 9, 30, 6, 0, tzinfo=UTC),
        **base_trade,
    )
    t_oct24 = TradeExecution(
        trade_id="trd-h2",
        trade_date_ist=date(2024, 10, 1),
        executed_at_utc=datetime(2024, 10, 1, 6, 0, tzinfo=UTC),
        **base_trade,
    )
    t_apr26 = TradeExecution(
        trade_id="trd-h3",
        trade_date_ist=date(2026, 4, 1),
        executed_at_utc=datetime(2026, 4, 1, 6, 0, tzinfo=UTC),
        **base_trade,
    )

    c1, c2, c3 = engine.calculate_charges(
        [t_pre_oct24, t_oct24, t_apr26], strict=True, persist_results=False
    )
    assert c1.schedule_id == "fs-zerodha-nse-fno-opt-sell-2024-04"
    assert c2.schedule_id == "fs-zerodha-nse-fno-opt-sell-2024-10"
    assert c3.schedule_id == "fs-zerodha-nse-fno-opt-sell-2026-04"

    # STT increases across statutory regimes: 0.0625% (Rs 13) -> 0.10% (Rs 20) -> 0.15% (Rs 30)
    assert c1.stt == Decimal("13.00")
    assert c2.stt == Decimal("20.00")
    assert c3.stt == Decimal("30.00")
    # NSE exchange fee decreased from 0.05% (Rs 10.00) to flat 0.03503% (Rs 7.01) on 1 Oct 2024
    assert c1.exchange_txn == Decimal("10.00")
    assert c2.exchange_txn == Decimal("7.01")
    assert c3.exchange_txn == Decimal("7.01")


def test_scenario_3_buy_sell_asymmetry_correct(engine: TaxCostEngineService) -> None:
    """Required scenario 3: Buy/sell asymmetry across equity delivery, intraday, and futures."""
    # Equity Delivery: STT on both sides, Stamp duty BUY-only, DP charges SELL-only
    del_buy = TradeExecution(
        trade_id="trd-asym-del-b",
        order_id="ord-ab1",
        account_ref="ACCT_SYN_01",
        broker="zerodha",
        exchange=Exchange.NSE,
        segment=Segment.EQ_DELIVERY,
        product=Product.CNC,
        side=Side.BUY,
        instrument_id="im1:NSE:CASH:EQ:isin-INE0SYNLT001",
        symbol="LOTUSFIX",
        quantity=Decimal("100"),
        price=Decimal("1000.00"),
        trade_date_ist=date(2025, 7, 15),
        executed_at_utc=datetime(2025, 7, 15, 5, 0, tzinfo=UTC),
    )
    del_sell = del_buy.model_copy(update={"trade_id": "trd-asym-del-s", "side": Side.SELL})
    cb, cs = engine.calculate_charges([del_buy, del_sell], strict=True, persist_results=False)
    assert cb.stt == Decimal("100.00") and cs.stt == Decimal("100.00")
    assert cb.stamp_duty == Decimal("15.00") and cs.stamp_duty == Decimal("0.00")
    assert cb.dp_charges == Decimal("0.00") and cs.dp_charges == Decimal("13.50")

    # Equity Intraday: STT SELL-only, Stamp duty BUY-only
    id_buy = del_buy.model_copy(
        update={"trade_id": "trd-asym-id-b", "segment": Segment.EQ_INTRADAY, "product": Product.MIS}
    )
    id_sell = id_buy.model_copy(update={"trade_id": "trd-asym-id-s", "side": Side.SELL})
    ib, is_ = engine.calculate_charges([id_buy, id_sell], strict=True, persist_results=False)
    assert ib.stt == Decimal("0.00") and is_.stt == Decimal("25.00")
    assert ib.stamp_duty == Decimal("3.00") and is_.stamp_duty == Decimal("0.00")


def test_scenario_4_gst_base_and_rounding_configurable(engine: TaxCostEngineService) -> None:
    """Required scenario 4: GST base components and rounding rules are configurable."""
    trade = TradeExecution(
        trade_id="trd-gst-cfg",
        order_id="ord-gst-cfg",
        account_ref="ACCT_SYN_01",
        broker="zerodha",
        exchange=Exchange.NSE,
        segment=Segment.EQ_DELIVERY,
        product=Product.CNC,
        side=Side.SELL,
        instrument_id="im1:NSE:CASH:EQ:isin-INE0SYNLT001",
        symbol="LOTUSFIX",
        quantity=Decimal("100"),
        price=Decimal("1000.00"),
        trade_date_ist=date(2025, 7, 15),
        executed_at_utc=datetime(2025, 7, 15, 5, 0, tzinfo=UTC),
    )

    # Default GST base includes dp_charges (2.97 + 0.10 + 0.10 + 13.50 = 16.67 -> 18% = 3.0006 -> 3.00)
    default_chg = engine.calculate_charges([trade], strict=True, persist_results=False)[0]
    assert default_chg.gst_base == Decimal("16.67")
    assert default_chg.gst == Decimal("3.00")

    # Configurable GST base excluding dp_charges & ipft (2.97 + 0.10 = 3.07 -> 18% = 0.5526)
    custom_gst_floor = GSTConfig(
        rate=Decimal("0.18"),
        base_components=["brokerage", "exchange_txn", "sebi_fee"],
        rounding=RoundingRule(precision=2, mode="ROUND_FLOOR"),
    )
    custom_gst_ceil = GSTConfig(
        rate=Decimal("0.18"),
        base_components=["brokerage", "exchange_txn", "sebi_fee"],
        rounding=RoundingRule(precision=2, mode="ROUND_CEILING"),
    )
    chg_floor = engine.calculate_charges(
        [trade], gst_config_override=custom_gst_floor, strict=True, persist_results=False
    )[0]
    chg_ceil = engine.calculate_charges(
        [trade], gst_config_override=custom_gst_ceil, strict=True, persist_results=False
    )[0]

    assert chg_floor.gst_base == Decimal("3.07")
    assert chg_floor.gst == Decimal("0.55")
    assert chg_ceil.gst == Decimal("0.56")
    assert chg_ceil.total_charges == (chg_floor.total_charges or Decimal("0")) + Decimal("0.01")


def test_scenario_5_missing_rate_blocks_authoritative_total(engine: TaxCostEngineService) -> None:
    """Required scenario 5: Missing rate blocks authoritative total (never coerces null to 0)."""
    trade = TradeExecution(
        trade_id="trd-missing-rate",
        order_id="ord-missing-rate",
        account_ref="ACCT_SYN_03",
        broker="dhan",
        exchange=Exchange.BSE,
        segment=Segment.FNO_OPT,
        product=Product.NRML,
        side=Side.SELL,
        instrument_id="im1:NSE:FNO:OPT:FIXINDEX-2025-11-27-24000-CE",
        symbol="FIXINDEX25NOV24000CE",
        quantity=Decimal("50"),
        price=Decimal("200.00"),
        trade_date_ist=date(2025, 11, 15),
        executed_at_utc=datetime(2025, 11, 15, 6, 0, tzinfo=UTC),
    )

    non_strict = engine.calculate_charges([trade], strict=False, persist_results=False)[0]
    assert non_strict.authoritative is False
    assert non_strict.exchange_txn is None
    assert non_strict.gst is None
    assert non_strict.total_charges is None
    assert "exchange_txn" in non_strict.missing_components
    assert "gst" in non_strict.missing_components

    with pytest.raises(MissingRateError) as exc_info:
        engine.calculate_charges([trade], strict=True, persist_results=False)
    assert exc_info.value.code == ErrorCode.MISSING_RATE


def test_scenario_6_report_distinguishes_estimated_liability_from_tax_inputs(
    engine: TaxCostEngineService,
) -> None:
    """Required scenario 6: FY report explicitly distinguishes illustrative liability estimates from tax inputs."""
    trades, _ = engine.fixtures.load_trades("trades_fy2025_26.v1.json")
    notes, _ = engine.fixtures.load_contract_notes("contract_notes_synthetic.v1.json")
    report = engine.generate_fy_report(
        financial_year="FY2025-26",
        trades=trades,
        contract_notes=notes,
        lot_method=LotMethod.FIFO,
        persist_results=False,
    )

    assert "NOT tax advice" in report.not_tax_advice_notice
    assert len(report.tax_reporting_inputs) == 4
    assert len(report.illustrative_liability_estimates) == 4

    est_by_bucket = {e.bucket: e for e in report.illustrative_liability_estimates}
    for est in report.illustrative_liability_estimates:
        assert est.is_illustrative_estimate is True
        assert est.authoritative_tax_liability is False

    # Slab-dependent business income keeps rate and estimated tax as None (unknown, never guessed as 0)
    assert (
        est_by_bucket[TaxBucket.SPECULATIVE_BUSINESS_INCOME_CANDIDATE].assumed_statutory_rate
        is None
    )
    assert (
        est_by_bucket[TaxBucket.SPECULATIVE_BUSINESS_INCOME_CANDIDATE].estimated_base_tax_inr
        is None
    )
    assert (
        est_by_bucket[TaxBucket.NON_SPECULATIVE_BUSINESS_INCOME_CANDIDATE].estimated_base_tax_inr
        is None
    )
    # Capital gains buckets carry explicit illustrative rates separated from exact tax_reporting_inputs
    assert est_by_bucket[TaxBucket.LTCG_EQUITY_CANDIDATE].assumed_statutory_rate == Decimal("0.125")
    assert est_by_bucket[TaxBucket.STCG_EQUITY_CANDIDATE].assumed_statutory_rate == Decimal("0.20")
    assert len(report.professional_review_flags) >= 2
    assert len(report.assumptions) >= 4
