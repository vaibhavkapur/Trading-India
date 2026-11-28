"""Local, read-mostly HTTP API (FastAPI). Loopback only; there is no authentication layer.

Ingestion is an operator action on the CLI and is intentionally not exposed over HTTP.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable
from datetime import date, datetime, timezone
from typing import Any, Callable, List, Optional

from fastapi import FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse

from . import __version__
from .container import Container, build_container
from .domain.errors import ErrorCode, ResearchError
from .domain.ids import IST
from .domain.models import (
    BriefRequest,
    Document,
    Evidence,
    FinancialFact,
    IssuerRef,
    ResearchBrief,
    SearchRequest,
    SearchResponse,
    SourceRegistry,
    UtcDatetime,
)
from .domain.periods import PeriodError, parse_period
from .services.point_in_time import select_versions
from .services.render import render_markdown
from .services.telemetry import current_correlation_id, log, new_correlation_id, set_correlation_id

_CORRELATION = re.compile(r"[A-Za-z0-9-]{8,64}")


def _error(status: int, code: str, message: str, details: Optional[dict[str, Any]] = None) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message, "correlation_id": current_correlation_id()}
    if details:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def create_app(container: Optional[Container] = None) -> FastAPI:
    box = container or build_container()
    box.store.initialize()
    app = FastAPI(
        title="Indian Financial Research Agent",
        version=__version__,
        description="Source-grounded research over synthetic filings. Fixture mode only; not investment advice.",
    )

    @app.middleware("http")
    async def observe(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        supplied = request.headers.get("x-correlation-id", "")
        set_correlation_id(supplied if _CORRELATION.fullmatch(supplied) else new_correlation_id())
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # the last line of defence: never leak internals to the client
            log("api.unhandled", logging.ERROR, method=request.method, path=request.url.path)
            response = _error(500, "internal_error", "an unexpected error occurred")
        response.headers["X-Correlation-ID"] = current_correlation_id()
        log(
            "api.request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return response

    @app.exception_handler(ResearchError)
    async def handled(_: Request, exc: ResearchError) -> JSONResponse:
        if exc.code is not ErrorCode.STORAGE_UNAVAILABLE:
            box.store.increment(f"api_errors_{exc.code.value}")
        return _error(exc.http_status, exc.code.value, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = [
            {"at": ".".join(str(p) for p in e["loc"]), "problem": e["msg"]} for e in exc.errors()[:10]
        ]
        return _error(
            400, ErrorCode.INVALID_INPUT.value, "the request failed validation", {"problems": problems}
        )

    def issuer_at(identifier: str, as_of: datetime) -> IssuerRef:
        return box.instruments.resolve(identifier, as_of.astimezone(IST).date())

    def now() -> datetime:
        return datetime.now(timezone.utc)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "mode": box.settings.mode,
            "storage": "sqlite",
            "registry_version": box.registry.version,
            "catalog_version": box.catalog.version,
            **box.store.stats(),
        }

    @app.get("/v1/sources", response_model=SourceRegistry)
    def sources() -> SourceRegistry:
        return box.registry.model

    @app.get("/v1/issuers", response_model=IssuerRef)
    def issuer(identifier: str = Query(min_length=1, max_length=80), on: Optional[date] = None) -> IssuerRef:
        return box.instruments.resolve(identifier, on or now().astimezone(IST).date())

    @app.get("/v1/documents", response_model=List[Document])
    def documents(
        issuer: Optional[str] = Query(default=None, max_length=80), as_of: Optional[UtcDatetime] = None
    ) -> list[Document]:
        moment = as_of or now()
        issuer_id = issuer_at(issuer, moment).issuer_id if issuer else None
        return box.store.list_documents(issuer_id, moment)

    @app.get("/v1/facts", response_model=List[FinancialFact])
    def facts(
        issuer: str = Query(min_length=1, max_length=80),
        as_of: Optional[UtcDatetime] = None,
        metric: Optional[str] = Query(default=None, max_length=64),
        period: Optional[str] = Query(default=None, max_length=40),
        basis: Optional[str] = Query(default=None, pattern="^(standalone|consolidated|unknown)$"),
    ) -> list[FinancialFact]:
        """Facts from the revisions that were current at ``as_of``."""
        moment = as_of or now()
        if metric is not None:
            box.catalog.require(metric)
        try:
            period_key = parse_period(period).key if period else None
        except PeriodError as exc:
            raise ResearchError(ErrorCode.INVALID_INPUT, str(exc)) from exc
        issuer_id = issuer_at(issuer, moment).issuer_id
        selection = select_versions(box.store.list_documents(issuer_id, moment), moment)
        return [
            f
            for f in box.store.facts_for_versions(selection.current_ids)
            if (metric is None or f.metric == metric)
            and (period_key is None or f.period.key == period_key)
            and (basis is None or f.basis == basis)
        ]

    @app.post("/v1/search", response_model=SearchResponse)
    def search(request: SearchRequest) -> SearchResponse:
        return box.search.search(request)

    @app.post("/v1/briefs", response_model=ResearchBrief)
    def build_brief(request: BriefRequest) -> ResearchBrief:
        return box.briefs.build(request)

    @app.get("/v1/briefs/{brief_id}", response_model=ResearchBrief)
    def get_brief(brief_id: str) -> ResearchBrief:
        return box.briefs.get(brief_id)

    @app.get("/v1/briefs/{brief_id}/markdown", response_class=PlainTextResponse)
    def brief_markdown(brief_id: str) -> PlainTextResponse:
        return PlainTextResponse(
            render_markdown(box.briefs.get(brief_id)), media_type="text/markdown; charset=utf-8"
        )

    @app.get("/v1/evidence/{evidence_id}", response_model=Evidence)
    def evidence(evidence_id: str, as_of: Optional[UtcDatetime] = None) -> Evidence:
        return box.evidence.resolve(evidence_id, as_of)

    @app.get("/v1/ingestion-runs")
    def ingestion_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[dict[str, Any]]:
        return box.store.list_runs(limit)

    @app.get("/v1/metrics")
    def metrics() -> dict[str, Any]:
        return {"counters": box.store.counters(), **box.store.stats()}

    return app
