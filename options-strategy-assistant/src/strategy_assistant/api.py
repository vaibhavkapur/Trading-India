"""Read-only analytical API. Logs contain generated IDs and fixed outcome codes."""

import json
import logging
from collections import Counter
from threading import Lock
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .contracts import Code, Problem, ScenarioRequest, ScenarioResult
from .fixtures import freshness, load_snapshot
from .service import analyze

STATUS = {Code.PERMISSION: 403, Code.SOURCE: 503, Code.STALE: 409}


def create_app(provider=load_snapshot):
    app = FastAPI(title="Options Strategy Assistant", version="1.0", docs_url=None, redoc_url=None)
    counts = Counter()
    lock = Lock()
    total_ms = 0.0

    @app.middleware("http")
    async def observe(request, call_next):
        nonlocal total_ms
        start = perf_counter()
        request.state.correlation_id = uuid4().hex
        request.state.outcome = "INTERNAL_ERROR"
        try:
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = request.state.correlation_id
            if response.status_code < 400:
                request.state.outcome = "SUCCESS"
            elif request.state.outcome == "INTERNAL_ERROR" and response.status_code < 500:
                request.state.outcome = "HTTP_REJECTED"
            return response
        finally:
            duration = round((perf_counter() - start) * 1000, 3)
            with lock:
                counts[request.state.outcome] += 1
                total_ms += duration
            logging.getLogger("uvicorn.error.assistant.requests").info(
                json.dumps(
                    {
                        "event": "request",
                        "id": request.state.correlation_id,
                        "outcome": request.state.outcome,
                        "duration_ms": duration,
                    }
                )
            )

    def failure(request, code, message):
        request.state.outcome = code.value
        return JSONResponse(
            status_code=STATUS.get(code, 422),
            content={
                "schema_version": "1.0",
                "code": code.value,
                "message": message,
                "correlation_id": request.state.correlation_id,
            },
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return failure(request, Code.INVALID, "Request does not match scenario schema 1.0.")

    @app.exception_handler(Problem)
    async def problem(request: Request, exc: Problem):
        return failure(request, exc.code, str(exc))

    @app.get("/health")
    def health():
        snapshot = provider()
        age = freshness(snapshot, snapshot.replay_at)
        return {
            "status": "ok",
            "mode": "fixture",
            "snapshot_id": snapshot.snapshot_id,
            "replay_age_seconds": age,
            "listed_contracts": len(snapshot.contracts),
            "premiums_available": sum(c.premium_paise is not None for c in snapshot.contracts),
            "volatilities_available": sum(c.iv_bps is not None for c in snapshot.contracts),
            "costs_available": snapshot.fee_paise_per_lot is not None,
            "short_margin_available": snapshot.short_margin_bps is not None,
        }

    @app.get("/metrics")
    def metrics():
        with lock:
            return {
                "completed_requests": sum(counts.values()),
                "outcomes": dict(counts),
                "total_duration_ms": round(total_ms, 3),
            }

    @app.post("/v1/scenarios", response_model=ScenarioResult)
    def scenario(request: ScenarioRequest):
        return analyze(request, provider())

    return app


app = create_app()
