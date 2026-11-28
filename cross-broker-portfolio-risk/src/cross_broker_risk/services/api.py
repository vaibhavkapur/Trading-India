"""Read-only HTTP API over the risk pipeline.

Every route is a GET; nothing here can place, modify or cancel an order or
move funds. The service binds to loopback by default and has no
authentication, which is acceptable only because it serves synthetic
fixtures on a developer machine. See docs/runbook.md before changing that.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable
from typing import Any, Callable, Optional

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse

from cross_broker_risk import __version__
from cross_broker_risk.adapters.fixture_provider import FixtureInputProvider
from cross_broker_risk.errors import ErrorCode, RiskEngineError
from cross_broker_risk.services.config import (
    Settings,
    load_risk_config,
    load_settings,
    load_stress_library,
)
from cross_broker_risk.services.observability import Metrics, configure_logging, log_event
from cross_broker_risk.services.pipeline import RiskEngine

_CORRELATION_ID = re.compile(r"[A-Za-z0-9-]{8,64}")

HTTP_STATUS = {
    ErrorCode.INVALID_INPUT: 400,
    ErrorCode.UNSUPPORTED_SCHEMA_VERSION: 422,
    ErrorCode.PERMISSION_DENIED: 403,
    ErrorCode.STALE_INPUT: 409,
    ErrorCode.CAPABILITY_MISSING: 501,
    ErrorCode.SOURCE_UNAVAILABLE: 503,
}


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or load_settings()
    configure_logging(settings.log_level)
    config = load_risk_config(settings.config_path)
    library = load_stress_library(settings.stress_library_path)
    metrics = Metrics()
    engine = RiskEngine(config, library, metrics=metrics)
    provider = FixtureInputProvider(
        settings.fixture_root,
        config.config.input_bounds.max_input_file_bytes,
        config.config.input_bounds.max_positions_per_snapshot,
    )

    app = FastAPI(
        title="Cross-Broker Portfolio Risk Engine",
        version=__version__,
        description="Read-only consolidated risk reports. Fixture mode only.",
    )

    @app.middleware("http")
    async def correlate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        supplied = request.headers.get("x-correlation-id", "")
        correlation_id = supplied if _CORRELATION_ID.fullmatch(supplied) else uuid.uuid4().hex
        request.state.correlation_id = correlation_id
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        metrics.inc("http_requests_total", path=path, status=str(response.status_code))
        metrics.observe("http_request_duration_seconds", time.perf_counter() - started)
        response.headers["X-Correlation-ID"] = correlation_id
        return response

    def error_response(
        request: Request, status: int, code: ErrorCode, message: str
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content={
                "error": {"code": code.value, "message": message},
                "correlation_id": request.state.correlation_id,
            },
        )

    @app.exception_handler(RiskEngineError)
    async def engine_error(request: Request, exc: RiskEngineError) -> JSONResponse:
        return error_response(request, HTTP_STATUS.get(exc.code, 500), exc.code, exc.message)

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        scenarios = provider.list_scenarios()
        return {
            "status": "ok" if scenarios else "degraded",
            "mode": settings.mode.value,
            "engine_version": __version__,
            "config_id": config.config.config_id,
            "stress_library_id": library.library_id,
            "option_model": engine.option_model_id,
            "fixture_scenarios": len(scenarios),
            "write_capabilities": [],
        }

    @app.get("/v1/scenarios")
    def scenarios() -> dict[str, Any]:
        return {"mode": settings.mode.value, "scenarios": provider.list_scenarios()}

    @app.get("/v1/risk-report")
    def risk_report(
        request: Request,
        scenario: str = Query("baseline", min_length=2, max_length=48),
    ) -> Response:
        if scenario not in provider.list_scenarios():
            log_event(
                "risk_report_rejected", request.state.correlation_id, reason="unknown_scenario"
            )
            return error_response(
                request, 404, ErrorCode.INVALID_INPUT, "unknown scenario; see /v1/scenarios"
            )
        report = engine.run(provider.load(scenario), request.state.correlation_id)
        return JSONResponse(
            content=report,
            headers={"X-Report-Completeness": report["completeness"]["status"]},
        )

    @app.get("/metrics")
    def metrics_endpoint() -> dict[str, Any]:
        return metrics.snapshot()

    return app
