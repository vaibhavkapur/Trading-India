"""The agent's HTTP API.

Three things can be done here: read the tool list, submit a request for the
agent to turn into a proposal, and check health. There is no route that
approves or executes; those belong to the policy gate and need the account
owner's credential, which this process never holds.

The API is stateless. Every proposal, decision and audit event lives in the
gate.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from atp_india import __version__
from atp_india.adapters.http import HttpPolicyGate, SandboxHttpTools
from atp_india.agent import Agent
from atp_india.config import Settings, load
from atp_india.domain.models import AgentOutcome, IntentRequest, ToolSpec
from atp_india.errors import AgentError, ConfigError, GateUnavailable
from atp_india.metrics import Metrics
from atp_india.planner.base import Planner
from atp_india.planner.llm import LLMPlanner, OpenAICompatibleClient
from atp_india.planner.rules import RuleBasedPlanner
from atp_india.tools import ToolGateway

log = logging.getLogger("atp_india.api")

MAX_BODY_BYTES = 16 * 1024


class _ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def _envelope(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def build_planner(settings: Settings) -> Planner:
    if settings.planner == "llm":
        client = OpenAICompatibleClient(settings.llm_base_url, settings.llm_api_key, settings.llm_model)
        return LLMPlanner(client, settings.llm_model)
    return RuleBasedPlanner()


def build_agent(settings: Settings) -> Agent:
    broker = SandboxHttpTools(settings.gate_url, settings.gate_agent_token, settings.http_timeout_seconds)
    gate = HttpPolicyGate(settings.gate_url, settings.gate_agent_token, settings.http_timeout_seconds)
    return Agent(
        build_planner(settings),
        broker,
        gate,
        agent_id=settings.agent_id,
        max_planner_steps=settings.max_planner_steps,
        proposal_ttl_seconds=settings.proposal_ttl_seconds,
    )


def create_app(settings: Settings, agent: Agent | None = None) -> FastAPI:
    agent = agent or build_agent(settings)
    metrics = Metrics()
    # No generated docs or schema routes: the route table below is the whole surface.
    app = FastAPI(
        title="ATP India agent API", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
    )

    def authenticated(request: Request) -> None:
        header = request.headers.get("authorization", "")
        scheme, _, presented = header.partition(" ")
        ok = scheme.lower() == "bearer" and hmac.compare_digest(
            presented.encode(), settings.api_token.encode()
        )
        if not ok:
            metrics.inc("agent_auth_failures_total")
            raise _ApiError(401, "UNAUTHENTICATED", "a valid bearer token is required")

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        started = time.perf_counter()
        length = request.headers.get("content-length", "")
        if request.method not in {"GET", "HEAD"} and not length.isdigit():
            # A body of undeclared size (chunked) could not be bounded here.
            response: Response = _envelope(411, "LENGTH_REQUIRED", "a Content-Length header is required")
        elif length.isdigit() and int(length) > MAX_BODY_BYTES:
            response = _envelope(413, "PAYLOAD_TOO_LARGE", "the request body is too large")
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        route = request.scope.get("route")
        # Route pattern, status and duration only: never the body, never a header.
        log.info(
            "request",
            extra={
                "route": getattr(route, "path", "unmatched"),
                "method": request.method,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return response

    @app.exception_handler(_ApiError)
    async def api_error(_: Request, exc: _ApiError) -> JSONResponse:
        return _envelope(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) or "body" for e in exc.errors()})
        return _envelope(
            422, "INVALID_REQUEST", f"the request does not fit the contract: {', '.join(fields)}"
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "NOT_FOUND"}.get(exc.status_code, "INVALID_REQUEST")
        status = 404 if exc.status_code == 405 else exc.status_code
        return _envelope(
            status, code, "no such route" if status == 404 else "the request could not be handled"
        )

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", extra={"error_type": type(exc).__name__})
        return _envelope(500, "INTERNAL", "the request failed; nothing was proposed")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "mode": settings.mode, "planner": agent.planner_name, "version": __version__}

    @app.get("/metrics", response_class=PlainTextResponse)
    def prometheus() -> str:
        return metrics.render()

    @app.get("/v1/tools", dependencies=[Depends(authenticated)])
    def tools() -> dict[str, list[ToolSpec]]:
        return {"tools": ToolGateway.specs()}

    @app.post("/v1/intents", dependencies=[Depends(authenticated)])
    def intents(body: IntentRequest) -> AgentOutcome:
        started = time.perf_counter()
        try:
            outcome = agent.handle(body)
        except GateUnavailable as exc:
            metrics.inc("agent_intents_total", status="GATE_UNAVAILABLE")
            raise _ApiError(503, exc.code, "the policy gate is unavailable; nothing was proposed") from exc
        except AgentError as exc:
            metrics.inc("agent_intents_total", status="ERROR")
            raise _ApiError(
                502, exc.code, "the request could not be completed; nothing was proposed"
            ) from exc
        finally:
            metrics.observe_intent_seconds(time.perf_counter() - started)
        metrics.inc("agent_intents_total", status=outcome.status)
        return outcome

    return app


class _JsonFormatter(logging.Formatter):
    _FIELDS = ("route", "method", "status", "duration_ms", "error_type")

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        entry.update({k: getattr(record, k) for k in self._FIELDS if hasattr(record, k)})
        return json.dumps(entry)


def main() -> int:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    try:
        settings = load(os.environ.get)
    except ConfigError as exc:
        log.error("configuration refused: %s", exc.message)
        return 2
    if settings.uses_dev_credentials:
        log.warning("public dev placeholder credentials are in use; loopback only")
    uvicorn.run(
        create_app(settings), host=settings.host, port=settings.port, log_config=None, access_log=False
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
