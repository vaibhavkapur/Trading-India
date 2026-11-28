"""High-level orchestration service for Indian trading charges, P&L, reconciliation, and FY reports."""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal
from typing import Any

from tax_cost_engine.adapters.broker_adapter import BrokerCapabilityGuard
from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.adapters.fixture_provider import FixtureProvider
from tax_cost_engine.adapters.instrument_master import InstrumentMasterAdapter
from tax_cost_engine.adapters.storage import LocalLedgerStore
from tax_cost_engine.domain.calculator import ChargeCalculator, ScheduleCatalog
from tax_cost_engine.domain.errors import EngineError
from tax_cost_engine.domain.fy_report import FYSummaryExporter
from tax_cost_engine.domain.ledger import LedgerResult, LotLedger
from tax_cost_engine.domain.models import (
    ChargeBreakdown,
    ContractNote,
    FeeSchedule,
    FYSummaryReport,
    GSTConfig,
    LotMethod,
    ReconciliationReport,
    RoundingRule,
    SourceRegister,
    TradeExecution,
)
from tax_cost_engine.domain.reconciler import ContractNoteReconciler
from tax_cost_engine.services.observability import MetricsCollector, RedactedJsonLogger


class TaxCostEngineService:
    """Coordinates fixture loading, calculation, lot accounting, reconciliation, persistence, and metrics."""

    def __init__(
        self,
        config: EngineConfig,
        *,
        persist: bool = True,
        as_of_ist: date | None = None,
    ) -> None:
        self.config = config
        self.logger = RedactedJsonLogger(level=config.log_level)
        self.metrics = MetricsCollector()
        self.capabilities = BrokerCapabilityGuard()
        self.fixtures = FixtureProvider(
            config.fixture_root, max_source_age_days=config.source_max_age_days
        )

        self.source_register: SourceRegister
        self.source_meta: dict[str, Any]
        self.source_register, self.source_meta = self.fixtures.load_source_register(
            as_of_ist=as_of_ist
        )
        self.schedules, self.schedules_sha256 = self.fixtures.load_fee_schedules()
        local_instruments, self.instruments_sha256 = self.fixtures.load_instruments()
        self.instrument_master = InstrumentMasterAdapter(
            local_instruments,
            upstream_manifest_path=config.instrument_master_manifest,
        )
        self.catalog = ScheduleCatalog(self.schedules)
        self.calculator = ChargeCalculator(self.catalog)
        self.exporter = FYSummaryExporter()
        self.store: LocalLedgerStore | None = LocalLedgerStore(config.db_path) if persist else None

        self.logger.emit(
            "INFO",
            "engine_initialized",
            mode=config.mode.value,
            schedules_loaded=len(self.schedules),
            sources_loaded=len(self.source_register.entries),
            instruments_loaded=len(self.instrument_master.list_instruments()),
            upstream_instrument_master=self.instrument_master.status.get("upstream_available"),
        )

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "schema_version": "1.0.0",
            "execution_mode": self.config.mode.value,
            "source_register": self.source_meta,
            "fee_schedules_count": len(self.schedules),
            "fee_schedules_sha256": self.schedules_sha256,
            "instrument_master": self.instrument_master.status,
            "storage": {
                "enabled": self.store is not None,
                "counts": self.store.counts() if self.store is not None else None,
            },
        }

    def calculate_charges(
        self,
        trades: list[TradeExecution],
        *,
        gst_config_override: GSTConfig | None = None,
        rounding_overrides: dict[str, RoundingRule] | None = None,
        strict: bool = False,
        persist_results: bool = True,
    ) -> list[ChargeBreakdown]:
        start = time.perf_counter()
        try:
            # Track DP charge once per (account_ref, broker, trade_date_ist, instrument_id) on equity delivery sells
            seen_dp_keys: set[tuple[str, str, date, str]] = set()
            results: list[ChargeBreakdown] = []
            blocked = 0
            for trade in trades:
                dp_key = (
                    trade.account_ref,
                    trade.broker,
                    trade.trade_date_ist,
                    trade.instrument_id,
                )
                apply_dp = dp_key not in seen_dp_keys
                breakdown = self.calculator.calculate(
                    trade,
                    gst_config_override=gst_config_override,
                    rounding_overrides=rounding_overrides,
                    apply_dp_charge=apply_dp,
                    strict=strict,
                )
                if breakdown.dp_charges is not None and breakdown.dp_charges > Decimal("0"):
                    seen_dp_keys.add(dp_key)
                if not breakdown.authoritative:
                    blocked += 1
                results.append(breakdown)

            if blocked:
                self.metrics.record_correctness("missing_rate_blocked", blocked)
            if persist_results and self.store is not None:
                self.store.upsert_breakdowns(results)

            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_operation("calculate_charges", duration_ms=elapsed_ms, success=True)
            self.logger.emit(
                "INFO",
                "charges_calculated",
                trade_count=len(trades),
                blocked_count=blocked,
                duration_ms=round(elapsed_ms, 3),
            )
            return results
        except EngineError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_operation(
                "calculate_charges",
                duration_ms=elapsed_ms,
                success=False,
                error_code=exc.code.value,
            )
            if exc.code.value == "MISSING_RATE":
                self.metrics.record_correctness("missing_rate_blocked", 1)
            self.logger.emit(
                "WARNING",
                "charges_calculation_failed",
                error_code=exc.code.value,
                message=exc.message,
            )
            raise

    def realize_pnl(
        self,
        trades: list[TradeExecution],
        *,
        lot_method: LotMethod = LotMethod.FIFO,
        strict_charges: bool = True,
        persist_results: bool = True,
    ) -> tuple[list[ChargeBreakdown], LedgerResult]:
        start = time.perf_counter()
        try:
            breakdowns = self.calculate_charges(
                trades, strict=strict_charges, persist_results=persist_results
            )
            ledger = LotLedger(lot_method=lot_method)
            result = ledger.process(
                trades,
                {b.trade_id: b for b in breakdowns},
                strict_charges=strict_charges,
            )
            if persist_results and self.store is not None:
                self.store.upsert_realized_events(result.realized_events)

            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_operation("realize_pnl", duration_ms=elapsed_ms, success=True)
            return breakdowns, result
        except EngineError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_operation(
                "realize_pnl",
                duration_ms=elapsed_ms,
                success=False,
                error_code=exc.code.value,
            )
            if exc.code.value == "LOT_SHORTFALL":
                self.metrics.record_correctness("lot_shortfall", 1)
            raise

    def reconcile_contract_notes(
        self,
        trades: list[TradeExecution],
        contract_notes: list[ContractNote],
        *,
        tolerance_inr: Decimal = Decimal("0.05"),
        stt_tolerance_inr: Decimal = Decimal("1.00"),
        include_unmatched_engine_trades: bool = False,
        persist_results: bool = True,
    ) -> ReconciliationReport:
        start = time.perf_counter()
        breakdowns = self.calculate_charges(trades, strict=False, persist_results=persist_results)
        reconciler = ContractNoteReconciler(
            tolerance_inr=tolerance_inr, stt_tolerance_inr=stt_tolerance_inr
        )
        report = reconciler.reconcile(
            breakdowns,
            contract_notes,
            include_unmatched_engine_trades=include_unmatched_engine_trades,
        )
        if report.discrepancy_count > 0:
            self.metrics.record_correctness("reconciliation_discrepancy", report.discrepancy_count)
        if persist_results and self.store is not None:
            self.store.save_reconciliation(report)

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self.metrics.record_operation("reconcile", duration_ms=elapsed_ms, success=True)
        return report

    def generate_fy_report(
        self,
        *,
        financial_year: str,
        trades: list[TradeExecution],
        contract_notes: list[ContractNote] | None = None,
        lot_method: LotMethod = LotMethod.FIFO,
        persist_results: bool = True,
    ) -> FYSummaryReport:
        start = time.perf_counter()
        try:
            breakdowns, ledger_res = self.realize_pnl(
                trades,
                lot_method=lot_method,
                strict_charges=True,
                persist_results=persist_results,
            )
            recon: ReconciliationReport | None = None
            if contract_notes:
                recon = ContractNoteReconciler().reconcile(breakdowns, contract_notes)
                if persist_results and self.store is not None:
                    self.store.save_reconciliation(recon)

            report = self.exporter.export(
                financial_year=financial_year,
                trades=trades,
                breakdowns=breakdowns,
                realized_events=ledger_res.realized_events,
                open_lots=ledger_res.open_lots,
                lot_method=lot_method,
                execution_mode=self.config.mode,
                reconciliation=recon,
                source_register_ids=[e.source_id for e in self.source_register.entries],
            )
            if persist_results and self.store is not None:
                self.store.save_fy_report(report)

            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_operation(
                "generate_fy_report", duration_ms=elapsed_ms, success=True
            )
            return report
        except EngineError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_operation(
                "generate_fy_report",
                duration_ms=elapsed_ms,
                success=False,
                error_code=exc.code.value,
            )
            raise

    def list_schedules(
        self,
        *,
        broker: str | None = None,
        segment: str | None = None,
    ) -> list[FeeSchedule]:
        items = self.catalog.schedules
        if broker:
            items = [s for s in items if s.broker.lower() == broker.lower()]
        if segment:
            items = [s for s in items if s.segment.value == segment.upper()]
        return items
