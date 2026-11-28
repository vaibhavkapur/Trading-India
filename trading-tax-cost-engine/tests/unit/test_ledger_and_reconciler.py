"""Unit tests for lot accounting (FIFO/LIFO/WAVG), tax buckets, and contract note reconciliation."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from tax_cost_engine.adapters.fixture_provider import FixtureProvider
from tax_cost_engine.domain.calculator import ChargeCalculator, ScheduleCatalog
from tax_cost_engine.domain.errors import LotShortfallError
from tax_cost_engine.domain.ledger import LotLedger
from tax_cost_engine.domain.models import (
    ContractNote,
    ContractNoteLine,
    Exchange,
    LotMethod,
    Product,
    ReconciliationStatus,
    Segment,
    Side,
    TaxBucket,
    TradeExecution,
)
from tax_cost_engine.domain.reconciler import ContractNoteReconciler

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _trade(
    tid: str,
    side: Side,
    qty: str,
    price: str,
    d: date,
    segment: Segment = Segment.EQ_DELIVERY,
    product: Product = Product.CNC,
) -> TradeExecution:
    return TradeExecution(
        trade_id=tid,
        order_id=f"ord-{tid}",
        account_ref="ACCT_SYN_01",
        broker="zerodha",
        exchange=Exchange.NSE,
        segment=segment,
        product=product,
        side=side,
        instrument_id="im1:NSE:CASH:EQ:isin-INE0SYNLT001",
        symbol="LOTUSFIX",
        quantity=Decimal(qty),
        price=Decimal(price),
        trade_date_ist=d,
        executed_at_utc=datetime(d.year, d.month, d.day, 6, 0, tzinfo=UTC),
    )


def test_fifo_splits_ltcg_and_stcg_and_excludes_stt_from_sec48_input() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    calc = ChargeCalculator(ScheduleCatalog(schedules))

    trades = [
        _trade("b1", Side.BUY, "100", "800.00", date(2024, 5, 10)),
        _trade("b2", Side.BUY, "50", "1000.00", date(2025, 5, 5)),
        _trade("s1", Side.SELL, "120", "1200.00", date(2025, 8, 20)),
    ]
    breakdowns = {t.trade_id: calc.calculate(t) for t in trades}
    res = LotLedger(LotMethod.FIFO).process(trades, breakdowns)

    assert len(res.realized_events) == 2
    by_bucket = {e.tax_classification.bucket: e for e in res.realized_events}
    assert TaxBucket.LTCG_EQUITY_CANDIDATE in by_bucket
    assert TaxBucket.STCG_EQUITY_CANDIDATE in by_bucket

    ltcg = by_bucket[TaxBucket.LTCG_EQUITY_CANDIDATE]
    stcg = by_bucket[TaxBucket.STCG_EQUITY_CANDIDATE]
    assert ltcg.closed_quantity == Decimal("100")
    assert ltcg.gross_pnl == Decimal("40000.00")
    assert ltcg.holding_days_min == 467
    # Tax input net gain excludes STT (so it is strictly higher than net_pnl_after_all_charges by stt_paid)
    assert ltcg.tax_input_net_gain_excluding_stt - ltcg.net_pnl_after_all_charges == ltcg.stt_paid

    assert stcg.closed_quantity == Decimal("20")
    assert stcg.gross_pnl == Decimal("4000.00")
    assert stcg.holding_days_min == 107

    # Remaining 30 shares stay open from lot b2
    assert len(res.open_lots) == 1
    assert res.open_lots[0].trade_id == "b2"
    assert res.open_lots[0].remaining_quantity == Decimal("30")


def test_lifo_and_weighted_average_produce_different_cost_basis() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    calc = ChargeCalculator(ScheduleCatalog(schedules))
    trades = [
        _trade("b1", Side.BUY, "100", "800.00", date(2025, 4, 10)),
        _trade("b2", Side.BUY, "100", "1000.00", date(2025, 5, 10)),
        _trade("s1", Side.SELL, "100", "1200.00", date(2025, 6, 10)),
    ]
    breakdowns = {t.trade_id: calc.calculate(t) for t in trades}

    fifo = LotLedger(LotMethod.FIFO).process(trades, breakdowns).realized_events[0]
    lifo = LotLedger(LotMethod.LIFO).process(trades, breakdowns).realized_events[0]
    wavg = LotLedger(LotMethod.WEIGHTED_AVERAGE).process(trades, breakdowns).realized_events[0]

    assert fifo.cost_basis == Decimal("80000.00")
    assert lifo.cost_basis == Decimal("100000.00")
    assert wavg.cost_basis == Decimal("90000.00")
    # Non-FIFO on equity delivery triggers CA professional review flag
    assert lifo.tax_classification.requires_professional_review is True
    assert wavg.tax_classification.requires_professional_review is True


def test_delivery_shortfall_raises_lot_shortfall() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    calc = ChargeCalculator(ScheduleCatalog(schedules))
    trades = [_trade("s-only", Side.SELL, "10", "1000.00", date(2025, 7, 1))]
    breakdowns = {t.trade_id: calc.calculate(t) for t in trades}

    with pytest.raises(LotShortfallError):
        LotLedger(LotMethod.FIFO).process(trades, breakdowns)


def test_fno_short_open_and_buy_cover_supported() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    calc = ChargeCalculator(ScheduleCatalog(schedules))
    trades = [
        _trade(
            "f-sell", Side.SELL, "50", "20200.00", date(2025, 11, 1), Segment.FNO_FUT, Product.NRML
        ),
        _trade(
            "f-buy", Side.BUY, "50", "20000.00", date(2025, 11, 2), Segment.FNO_FUT, Product.NRML
        ),
    ]
    breakdowns = {t.trade_id: calc.calculate(t) for t in trades}
    res = LotLedger(LotMethod.FIFO).process(trades, breakdowns)

    assert len(res.realized_events) == 1
    ev = res.realized_events[0]
    assert ev.gross_pnl == Decimal("10000.00")
    assert ev.tax_classification.bucket == TaxBucket.NON_SPECULATIVE_BUSINESS_INCOME_CANDIDATE
    assert ev.tax_classification.requires_professional_review is True


def test_reconciler_handles_match_tolerance_discrepancy_and_missing() -> None:
    schedules, _ = FixtureProvider(FIXTURES).load_fee_schedules()
    calc = ChargeCalculator(ScheduleCatalog(schedules))
    t1 = _trade("t1", Side.BUY, "100", "1000.00", date(2025, 7, 15))
    t2 = _trade("t2", Side.BUY, "100", "1000.00", date(2025, 7, 16))
    b1 = calc.calculate(t1)
    b2 = calc.calculate(t2)

    note = ContractNote(
        contract_note_id="cn-test-1",
        broker="zerodha",
        trade_date_ist=date(2025, 7, 15),
        account_ref="ACCT_SYN_01",
        lines=[
            # Exact match
            ContractNoteLine(
                trade_id="t1",
                order_id="ord-t1",
                brokerage=b1.brokerage,
                stt=b1.stt,
                exchange_txn=b1.exchange_txn,
                ipft=b1.ipft,
                sebi_fee=b1.sebi_fee,
                stamp_duty=b1.stamp_duty,
                dp_charges=b1.dp_charges,
                gst=b1.gst,
                total_charges=b1.total_charges,
            ),
            # Within tolerance (Rs 0.02 GST rounding drift)
            ContractNoteLine(
                trade_id="t2",
                order_id="ord-t2",
                brokerage=b2.brokerage,
                stt=b2.stt,
                exchange_txn=b2.exchange_txn,
                ipft=b2.ipft,
                sebi_fee=b2.sebi_fee,
                stamp_duty=b2.stamp_duty,
                dp_charges=b2.dp_charges,
                gst=(b2.gst or Decimal("0")) + Decimal("0.02"),
                total_charges=(b2.total_charges or Decimal("0")) + Decimal("0.02"),
            ),
            # Missing in engine
            ContractNoteLine(
                trade_id="t-missing",
                order_id="ord-missing",
                total_charges=Decimal("50.00"),
            ),
        ],
    )
    report = ContractNoteReconciler().reconcile([b1, b2], [note])
    statuses = {d.trade_id: d.status for d in report.diffs}
    assert statuses["t1"] == ReconciliationStatus.MATCHED
    assert statuses["t2"] == ReconciliationStatus.WITHIN_TOLERANCE
    assert statuses["t-missing"] == ReconciliationStatus.MISSING_IN_ENGINE
    assert report.matched_count == 1
    assert report.within_tolerance_count == 1
    assert report.missing_count == 1
