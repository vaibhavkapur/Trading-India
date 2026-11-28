"""FastAPI read-only HTTP service for volatility surface calibration, queries, diagnostics, and plots."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from india_vol_surface.config import EngineSettings
from india_vol_surface.domain.contracts import ChainSnapshot, SmileModel
from india_vol_surface.errors import SurfaceEngineError
from india_vol_surface.observability import new_correlation_id
from india_vol_surface.services.engine import SurfaceEngineService


class BuildSurfaceRequest(BaseModel):
    snapshot: ChainSnapshot
    preferred_model: SmileModel = SmileModel.SVI
    reject_on_arbitrage: bool = False
    enforce_freshness: bool = True
    require_tick_alignment: bool = False


class SurfaceQueryRequest(BaseModel):
    expiry_years: Optional[float] = None
    expiry_date: Optional[date] = None
    strike: Optional[Decimal] = None
    log_moneyness: Optional[float] = None
    allow_extrapolation: bool = False


def create_app(
    settings: Optional[EngineSettings] = None,
    service: Optional[SurfaceEngineService] = None,
) -> FastAPI:
    """Create a FastAPI application bound to the SurfaceEngineService."""
    svc = service or SurfaceEngineService(settings=settings or EngineSettings.from_env())
    app = FastAPI(
        title="Indian Volatility Surface Engine",
        version="0.1.0",
        description=(
            "Offline-first read-only implied-volatility surface engine for Indian index options "
            "with static arbitrage diagnostics, sparse-data uncertainty, and Plotly plots."
        ),
    )
    app.state.engine = svc

    @app.exception_handler(SurfaceEngineError)
    async def _handle_engine_error(
        request: Request,
        exc: SurfaceEngineError,
    ) -> JSONResponse:
        cid = request.headers.get("x-correlation-id") or new_correlation_id()
        return JSONResponse(
            status_code=exc.http_status,
            content=exc.to_payload(correlation_id=cid),
            headers={"X-Correlation-ID": cid},
        )

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return svc.health()

    @app.get("/metrics")
    def metrics() -> Dict[str, Any]:
        return svc.metrics.snapshot()

    @app.get("/capabilities")
    def capabilities() -> Dict[str, Any]:
        return svc.capabilities()

    @app.post("/v1/surfaces/build")
    def build_surface_endpoint(
        body: BuildSurfaceRequest,
        x_correlation_id: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        result = svc.build_from_snapshot(
            snapshot=body.snapshot,
            preferred_model=body.preferred_model,
            reject_on_arbitrage=body.reject_on_arbitrage,
            enforce_freshness=body.enforce_freshness,
            require_tick_alignment=body.require_tick_alignment,
            correlation_id=x_correlation_id,
        )
        return result.model_dump(mode="json")

    @app.post("/v1/surfaces/scenario/{scenario}")
    def build_fixture_scenario(
        scenario: str,
        preferred_model: SmileModel = Query(default=SmileModel.SVI),
        reject_on_arbitrage: bool = Query(default=False),
        x_correlation_id: Optional[str] = Header(default=None),
    ) -> Dict[str, Any]:
        result = svc.build_from_fixture(
            scenario=scenario,
            preferred_model=preferred_model,
            reject_on_arbitrage=reject_on_arbitrage,
            correlation_id=x_correlation_id,
        )
        return result.model_dump(mode="json")

    @app.get("/v1/surfaces/{surface_id}")
    def get_surface(surface_id: str) -> Dict[str, Any]:
        return svc.get_surface(surface_id).model_dump(mode="json")

    @app.post("/v1/surfaces/{surface_id}/query")
    def query_surface(surface_id: str, body: SurfaceQueryRequest) -> Dict[str, Any]:
        res = svc.query_surface(
            surface_id=surface_id,
            expiry_years=body.expiry_years,
            expiry_date=body.expiry_date,
            strike=body.strike,
            log_moneyness=body.log_moneyness,
            allow_extrapolation=body.allow_extrapolation,
        )
        return res.model_dump(mode="json")

    @app.get("/v1/surfaces/{surface_id}/diagnostics")
    def surface_diagnostics(surface_id: str) -> Dict[str, Any]:
        res = svc.get_surface(surface_id)
        return {
            "surface_id": res.surface_id,
            "is_arbitrage_free": res.is_arbitrage_free,
            "has_arbitrage_violations": res.has_arbitrage_violations,
            "has_sparse_expiries": res.has_sparse_expiries,
            "min_butterfly_density": res.min_butterfly_density,
            "min_call_convexity": res.min_call_convexity,
            "min_calendar_variance_diff": res.min_calendar_variance_diff,
            "arbitrage_diagnostics": [d.model_dump(mode="json") for d in res.arbitrage_diagnostics],
            "sparse_diagnostics": [s.model_dump(mode="json") for s in res.sparse_diagnostics],
            "rejection_counts": res.rejection_counts,
            "warnings": res.warnings,
        }

    @app.get("/v1/surfaces/{surface_id}/plot")
    def surface_plot(
        surface_id: str,
        view: str = Query(default="3d", pattern="^(3d|smiles|json)$"),
    ) -> Any:
        payload = svc.get_plots(surface_id)
        if view == "json":
            return {
                "surface_id": payload["surface_id"],
                "surface_3d_spec": payload["surface_3d_spec"],
                "smiles_2d_spec": payload["smiles_2d_spec"],
            }
        html_key = "surface_3d_html" if view == "3d" else "smiles_2d_html"
        return HTMLResponse(content=str(payload[html_key]))

    return app
