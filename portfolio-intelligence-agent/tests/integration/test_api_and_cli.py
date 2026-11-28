"""Integration tests for FastAPI endpoints, CLI, observability metrics, and deterministic reruns."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from portfolio_intel.config import Settings
from portfolio_intel.services.api import create_app
from portfolio_intel.services.cli import main as cli_main

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = PROJECT_ROOT / "fixtures"


def _client() -> TestClient:
    app = create_app(settings=Settings(fixture_dir=FIXTURE_DIR))
    return TestClient(app)


def test_api_health_scenarios_analyze_explain_and_metrics() -> None:
    client = _client()

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["read_only"] is True

    ui = client.get("/")
    assert ui.status_code == 200
    assert "Indian Portfolio Intelligence Agent" in ui.text

    scenarios = client.get("/api/v1/scenarios")
    assert scenarios.status_code == 200
    assert "baseline" in scenarios.json()["scenarios"]
    assert "unavailable_broker" in scenarios.json()["scenarios"]

    analyze1 = client.get("/api/v1/portfolio/analyze?scenario=baseline")
    analyze2 = client.get("/api/v1/portfolio/analyze?scenario=baseline")
    assert analyze1.status_code == 200
    assert analyze2.status_code == 200
    # Rerun determinism: exact same totals & explanation claims
    assert analyze1.json()["exposure"]["total_equity_holdings_inr"] == "940000.00"
    assert (
        analyze1.json()["exposure"]["total_equity_holdings_inr"]
        == analyze2.json()["exposure"]["total_equity_holdings_inr"]
    )
    assert analyze1.json()["explanation"]["grounded_verified"] is True

    explain = client.get("/api/v1/portfolio/explain?scenario=unavailable_broker")
    assert explain.status_code == 200
    assert explain.json()["coverage_status"] == "PARTIAL"

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert metrics.json()["request_count"] >= 3
    assert metrics.json()["success_count"] >= 3


def test_api_blocks_write_tool_and_runs_shock_simulation() -> None:
    client = _client()

    blocked = client.post("/api/v1/tools/execute", json={"operation": "place_order"})
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "WRITE_OPERATION_DENIED"

    allowed = client.post("/api/v1/tools/execute", json={"operation": "get_holdings"})
    assert allowed.status_code == 200
    assert allowed.json()["available_accounts"] == 4

    shock = client.post(
        "/api/v1/portfolio/shock?scenario=baseline",
        json={
            "name": "Financials -15% Shock",
            "default_equity_shock_pct": "-5",
            "sector_shocks_pct": {"Financials": "-15"},
        },
    )
    assert shock.status_code == 200
    data = shock.json()
    # Financials = 400,000 * -15% = -60,000; Other 540,000 * -5% = -27,000; Total = -87,000
    assert data["total_equity_impact_inr"] == "-87000.00"


def test_cli_demo_and_analyze_export(tmp_path: Path) -> None:
    out_json = tmp_path / "baseline.json"
    rc = cli_main(
        ["analyze", "--scenario", "baseline", "--format", "json", "--output", str(out_json)]
    )
    assert rc == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["exposure"]["total_equity_holdings_inr"] == "940000.00"
    assert payload["explanation"]["grounded_verified"] is True
