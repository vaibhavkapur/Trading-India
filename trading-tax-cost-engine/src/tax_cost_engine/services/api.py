"""FastAPI HTTP service exposing read-only and deterministic tax/cost computation endpoints."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.domain.errors import EngineError
from tax_cost_engine.domain.models import (
    ContractNote,
    GSTConfig,
    LotMethod,
    RoundingRule,
    TradeExecution,
)
from tax_cost_engine.services.engine import TaxCostEngineService
from tax_cost_engine.services.observability import (
    get_correlation_id,
    new_correlation_id,
    set_correlation_id,
)


class CalculateChargesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trades: list[TradeExecution] = Field(min_length=1)
    gst_config_override: GSTConfig | None = None
    rounding_overrides: dict[str, RoundingRule] | None = None
    strict: bool = False


class RealizePnLRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trades: list[TradeExecution] = Field(min_length=1)
    lot_method: LotMethod = LotMethod.FIFO
    strict_charges: bool = True


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trades: list[TradeExecution] = Field(min_length=1)
    contract_notes: list[ContractNote] = Field(min_length=1)
    tolerance_inr: Decimal = Decimal("0.05")
    stt_tolerance_inr: Decimal = Decimal("1.00")
    include_unmatched_engine_trades: bool = False


class FYReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    financial_year: str = "FY2025-26"
    trades: list[TradeExecution] = Field(min_length=1)
    contract_notes: list[ContractNote] | None = None
    lot_method: LotMethod = LotMethod.FIFO


def create_app(service: TaxCostEngineService | None = None) -> FastAPI:
    engine = service or TaxCostEngineService(EngineConfig.from_env())
    app = FastAPI(
        title="Indian Trading Tax & Cost Engine",
        version="0.1.0",
        description=(
            "Effective-dated Indian brokerage & statutory trading charge calculator, "
            "realized P&L ledger, contract-note reconciler, and FY summary exporter. "
            "Fixture-mode MVP; not tax advice."
        ),
    )

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next: Any) -> Any:
        incoming = request.headers.get("X-Correlation-ID")
        if incoming:
            set_correlation_id(incoming)
        else:
            new_correlation_id()
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = get_correlation_id()
        return response

    @app.exception_handler(EngineError)
    async def engine_error_handler(_request: Request, exc: EngineError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={
                "schema_version": "1.0.0",
                "correlation_id": get_correlation_id(),
                **exc.to_dict(),
            },
        )

    @app.get("/health")
    def health() -> dict[str, Any]:
        return engine.health()

    @app.get("/v1/metrics")
    def metrics() -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "execution_mode": engine.config.mode.value,
            "metrics": engine.metrics.snapshot(),
        }

    @app.get("/v1/capabilities")
    def capabilities(broker: str | None = Query(default=None)) -> dict[str, Any]:
        return engine.capabilities.list_capabilities(broker=broker)

    @app.get("/v1/sources")
    def sources() -> dict[str, Any]:
        return {
            "meta": engine.source_meta,
            "register": engine.source_register.model_dump(mode="json"),
        }

    @app.get("/v1/schedules")
    def schedules(
        broker: str | None = Query(default=None),
        segment: str | None = Query(default=None),
    ) -> dict[str, Any]:
        items = engine.list_schedules(broker=broker, segment=segment)
        return {
            "schema_version": "1.0.0",
            "count": len(items),
            "schedules": [s.model_dump(mode="json") for s in items],
        }

    @app.post("/v1/charges/calculate")
    def calculate_charges(req: CalculateChargesRequest) -> dict[str, Any]:
        breakdowns = engine.calculate_charges(
            req.trades,
            gst_config_override=req.gst_config_override,
            rounding_overrides=req.rounding_overrides,
            strict=req.strict,
        )
        return {
            "schema_version": "1.0.0",
            "correlation_id": get_correlation_id(),
            "count": len(breakdowns),
            "breakdowns": [b.model_dump(mode="json") for b in breakdowns],
        }

    @app.post("/v1/pnl/realize")
    def realize_pnl(req: RealizePnLRequest) -> dict[str, Any]:
        breakdowns, ledger_res = engine.realize_pnl(
            req.trades,
            lot_method=req.lot_method,
            strict_charges=req.strict_charges,
        )
        return {
            "schema_version": "1.0.0",
            "correlation_id": get_correlation_id(),
            "lot_method": req.lot_method.value,
            "charge_breakdowns": [b.model_dump(mode="json") for b in breakdowns],
            "realized_events": [e.model_dump(mode="json") for e in ledger_res.realized_events],
            "open_lots": [lot.model_dump(mode="json") for lot in ledger_res.open_lots],
        }

    @app.post("/v1/reconcile")
    def reconcile(req: ReconcileRequest) -> dict[str, Any]:
        report = engine.reconcile_contract_notes(
            req.trades,
            req.contract_notes,
            tolerance_inr=req.tolerance_inr,
            stt_tolerance_inr=req.stt_tolerance_inr,
            include_unmatched_engine_trades=req.include_unmatched_engine_trades,
        )
        return report.model_dump(mode="json")

    @app.post("/v1/reports/fy")
    def fy_report(req: FYReportRequest) -> dict[str, Any]:
        report = engine.generate_fy_report(
            financial_year=req.financial_year,
            trades=req.trades,
            contract_notes=req.contract_notes,
            lot_method=req.lot_method,
        )
        return report.model_dump(mode="json")

    return app
