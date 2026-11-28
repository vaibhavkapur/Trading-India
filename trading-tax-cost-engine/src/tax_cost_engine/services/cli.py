"""CLI entry point for reproducible offline demo, health inspection, and local API server."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal

import uvicorn

from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.domain.errors import EngineError
from tax_cost_engine.domain.models import (
    Exchange,
    LotMethod,
    Product,
    Segment,
    Side,
    TradeExecution,
)
from tax_cost_engine.services.api import create_app
from tax_cost_engine.services.engine import TaxCostEngineService


def run_demo() -> int:
    cfg = EngineConfig.from_env()
    svc = TaxCostEngineService(cfg, persist=True, as_of_ist=date(2026, 11, 28))

    print("=== Indian Trading Tax & Cost Engine — Offline Synthetic Demo ===")
    print(
        f"Mode: {cfg.mode.value} | Sources loaded: {len(svc.source_register.entries)} | Schedules: {len(svc.schedules)}"
    )

    # 1. Historical rate transition demonstration (Oct 2024 & Apr 2026 STT regimes)
    golden_cases, _ = svc.fixtures.load_golden_cases()
    regime_cases = [c for c in golden_cases if c["case_id"].startswith("G5")]
    print("\n[1] Historical Effective-Date Selection (NSE Index Options SELL, Rs 20,000 premium):")
    for case in regime_cases:
        trade = TradeExecution.model_validate(case["trade"])
        chg = svc.calculate_charges([trade], persist_results=False)[0]
        print(
            f"  - {trade.trade_date_ist} -> {chg.schedule_id} | "
            f"STT={chg.stt} INR | Exch={chg.exchange_txn} INR | GST={chg.gst} INR | Total={chg.total_charges} INR"
        )

    # 2. Full FY2025-26 ledger, reconciliation, and FY summary export
    trades, _ = svc.fixtures.load_trades("trades_fy2025_26.v1.json")
    notes, _ = svc.fixtures.load_contract_notes("contract_notes_synthetic.v1.json")
    recon = svc.reconcile_contract_notes(trades, notes)
    fy_report = svc.generate_fy_report(
        financial_year="FY2025-26",
        trades=trades,
        contract_notes=notes,
        lot_method=LotMethod.FIFO,
    )

    print("\n[2] FY2025-26 Realized P&L & Tax-Reporting Inputs (FIFO):")
    print(
        f"  Trades in FY: {fy_report.trade_count} | Realized events: {fy_report.realized_event_count} | "
        f"Open lots: {fy_report.open_lot_count} | Total charges: Rs {fy_report.charges_summary['total_charges']}"
    )
    for bucket in fy_report.tax_reporting_inputs:
        print(
            f"  - {bucket.bucket.value}: gross_pnl=Rs {bucket.gross_pnl}, "
            f"net_after_all_charges=Rs {bucket.net_pnl_after_all_charges}, "
            f"tax_input_net=Rs {bucket.tax_input_net_gain_excluding_stt} "
            f"(CA review={bucket.requires_professional_review})"
        )

    print("\n[3] Illustrative Estimates (Explicitly Separated from Tax Inputs; NOT Tax Advice):")
    for est in fy_report.illustrative_liability_estimates:
        print(
            f"  - {est.bucket.value}: base=Rs {est.taxable_base_input} | "
            f"rate={est.assumed_statutory_rate} | est_base_tax={est.estimated_base_tax_inr} | "
            f"authoritative_tax_liability={est.authoritative_tax_liability}"
        )

    print("\n[4] Synthetic Contract Note Reconciliation:")
    print(
        f"  Lines compared: {recon.total_lines_compared} | matched={recon.matched_count} | "
        f"within_tolerance={recon.within_tolerance_count} | discrepancies={recon.discrepancy_count}"
    )
    for diff in recon.diffs:
        print(
            f"  - {diff.trade_id} ({diff.contract_note_id}): {diff.status.value} "
            f"(engine=Rs {diff.engine_total}, note=Rs {diff.contract_note_total}, diff={diff.total_difference})"
        )

    # 3. Project-specific failure scenario: missing rate blocks authoritative total
    print("\n[5] Failure Scenario — Missing Rate Blocks Authoritative Total (Dhan BSE F&O Option):")
    missing_rate_trade = TradeExecution(
        trade_id="trd-fail-missing-rate",
        order_id="ord-fail-missing-rate",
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
    blocked = svc.calculate_charges([missing_rate_trade], strict=False, persist_results=False)[0]
    print(
        f"  - authoritative={blocked.authoritative} | total_charges={blocked.total_charges} | "
        f"missing_components={blocked.missing_components}"
    )
    try:
        svc.calculate_charges([missing_rate_trade], strict=True, persist_results=False)
    except EngineError as exc:
        print(f"  - strict=True error_code={exc.code.value}: {exc.message}")

    print(f"\nNotice: {fy_report.not_tax_advice_notice}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Indian Trading Tax & Cost Engine CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run baseline + failure-scenario synthetic demo")
    sub.add_parser("health", help="Print JSON service health and source coverage")
    sub.add_parser("serve", help="Run read-only/compute FastAPI server on configured host/port")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return run_demo()
    if args.command == "health":
        cfg = EngineConfig.from_env()
        svc = TaxCostEngineService(cfg, persist=False)
        print(json.dumps(svc.health(), indent=2))
        return 0
    if args.command == "serve":
        cfg = EngineConfig.from_env()
        app = create_app(TaxCostEngineService(cfg, persist=True))
        uvicorn.run(app, host=cfg.api_host, port=cfg.api_port, log_level=cfg.log_level.lower())
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
