import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .domain import Error, MarginRequest
from .service import Engine


def create_app(env=None):
    engine = Engine(os.environ if env is None else env)
    app = FastAPI(title="Indian F&O margin preview", version="1.0")

    @app.exception_handler(Error)
    async def domain_error(_request: Request, exc: Error):
        status = {"PERMISSION_DENIED": 403, "STALE_INPUT": 409, "SOURCE_UNAVAILABLE": 503}.get(
            exc.code, 422
        )
        return JSONResponse(
            status_code=status, content={"error_code": exc.code, "message": str(exc)}
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _exc: RequestValidationError):
        with engine.lock:
            engine.counts.update(["requests", "INVALID_INPUT"])
        return JSONResponse(
            status_code=422,
            content={"error_code": "INVALID_INPUT", "message": "invalid margin request"},
        )

    @app.get("/health")
    def health():
        return engine.health()

    @app.post("/v1/estimate")
    def estimate(request: MarginRequest):
        return engine.evaluate(request.model_dump())

    return app
