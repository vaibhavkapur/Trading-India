"""FastAPI application exposing read-only portfolio intelligence endpoints and local UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
from portfolio_intel.config import Settings
from portfolio_intel.domain.models import ScenarioShock
from portfolio_intel.errors import (
    AdapterError,
    CapabilityError,
    ExplanationGroundingError,
    ValidationError,
)
from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService


class ToolExecuteRequest(BaseModel):
    operation: str = Field(min_length=1)
    scenario: str | None = None


def create_app(
    *,
    settings: Settings | None = None,
    service: PortfolioIntelligenceService | None = None,
) -> FastAPI:
    project_root = Path(__file__).resolve().parents[3]
    cfg = settings or Settings.from_env(base_dir=project_root)
    svc = service or PortfolioIntelligenceService(
        settings=cfg,
        adapter=FixturePortfolioAdapter(cfg.fixture_dir),
    )

    app = FastAPI(
        title="Indian Portfolio Intelligence Agent",
        version="0.1.0",
        description=(
            "Read-only consolidated explanation of exposure, holdings overlap, P&L, "
            "and risk across Indian brokerage accounts."
        ),
    )
    app.state.service = svc

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        web_file = project_root / "web" / "index.html"
        if web_file.exists():
            return HTMLResponse(web_file.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>Indian Portfolio Intelligence Agent</h1><p>Use /docs</p>")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return svc.health_status()

    @app.get("/metrics")
    def metrics() -> dict[str, Any]:
        return svc.metrics.snapshot()

    @app.get("/api/v1/scenarios")
    def list_scenarios() -> dict[str, Any]:
        return {"scenarios": list(svc.list_scenarios()), "default": cfg.default_scenario}

    @app.get("/api/v1/portfolio/analyze")
    def analyze_portfolio(
        scenario: str = Query(default=cfg.default_scenario),
    ) -> dict[str, Any]:
        try:
            report = svc.generate_report(scenario=scenario)
            return report.model_dump(mode="json")
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        except CapabilityError as exc:
            raise HTTPException(status_code=403, detail=exc.to_dict()) from exc
        except AdapterError as exc:
            raise HTTPException(status_code=404, detail=exc.to_dict()) from exc
        except ExplanationGroundingError as exc:
            raise HTTPException(status_code=500, detail=exc.to_dict()) from exc

    @app.get("/api/v1/portfolio/explain")
    def explain_portfolio(
        scenario: str = Query(default=cfg.default_scenario),
    ) -> dict[str, Any]:
        try:
            report = svc.generate_report(scenario=scenario)
            return report.explanation.model_dump(mode="json")
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        except CapabilityError as exc:
            raise HTTPException(status_code=403, detail=exc.to_dict()) from exc
        except AdapterError as exc:
            raise HTTPException(status_code=404, detail=exc.to_dict()) from exc

    @app.post("/api/v1/portfolio/shock")
    def shock_portfolio(
        shock: ScenarioShock,
        scenario: str = Query(default=cfg.default_scenario),
    ) -> dict[str, Any]:
        try:
            result = svc.run_shock(shock, scenario=scenario)
            return result.model_dump(mode="json")
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc
        except AdapterError as exc:
            raise HTTPException(status_code=404, detail=exc.to_dict()) from exc

    @app.post("/api/v1/tools/execute")
    def execute_tool(req: ToolExecuteRequest) -> dict[str, Any]:
        """Read-only tool gateway demonstrating fail-closed denial of write operations."""
        try:
            return svc.execute_read_only_tool(req.operation, scenario=req.scenario)
        except CapabilityError as exc:
            raise HTTPException(status_code=403, detail=exc.to_dict()) from exc
        except AdapterError as exc:
            raise HTTPException(status_code=404, detail=exc.to_dict()) from exc

    return app
