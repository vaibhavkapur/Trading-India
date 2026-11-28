"""Integration tests for FastAPI endpoints, deterministic reruns, and reproduction bundles."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from india_vol_surface.config import EngineSettings
from india_vol_surface.services.api import create_app
from india_vol_surface.services.engine import SurfaceEngineService

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "v1"


def _make_client(tmp_path: Path) -> TestClient:
    settings = EngineSettings(fixture_dir=FIXTURE_DIR, report_dir=tmp_path)
    service = SurfaceEngineService(settings=settings)
    app = create_app(settings=settings, service=service)
    return TestClient(app)


def test_api_build_query_diagnostics_and_plots(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_cap = client.get("/capabilities")
    assert r_cap.status_code == 200
    assert "upstox" in r_cap.json()["providers"]

    # Build clean fixture scenario
    r_build = client.post(
        "/v1/surfaces/scenario/clean",
        headers={"X-Correlation-ID": "corr-test-001"},
    )
    assert r_build.status_code == 200
    data = r_build.json()
    surface_id = data["surface_id"]
    assert data["is_arbitrage_free"] is True
    assert data["correlation_id"] == "corr-test-001"

    # Interior query succeeds
    t_mid = data["fits"][1]["time_to_expiry_years"]
    r_q = client.post(
        f"/v1/surfaces/{surface_id}/query",
        json={"expiry_years": t_mid, "strike": "24500.00"},
    )
    assert r_q.status_code == 200
    assert r_q.json()["extrapolated"] is False

    # Extrapolation rejected by default with structured error code
    r_extrap_deny = client.post(
        f"/v1/surfaces/{surface_id}/query",
        json={"expiry_years": t_mid, "strike": "32000.00", "allow_extrapolation": False},
    )
    assert r_extrap_deny.status_code == 422
    assert r_extrap_deny.json()["error_code"] == "EXTRAPOLATION_REJECTED"

    # Extrapolation opt-in returns explicit label
    r_extrap_ok = client.post(
        f"/v1/surfaces/{surface_id}/query",
        json={"expiry_years": t_mid, "strike": "32000.00", "allow_extrapolation": True},
    )
    assert r_extrap_ok.status_code == 200
    assert r_extrap_ok.json()["extrapolated"] is True
    assert "strike" in r_extrap_ok.json()["extrapolation_axes"]

    # Diagnostics & Plotly HTML/JSON endpoints
    r_diag = client.get(f"/v1/surfaces/{surface_id}/diagnostics")
    assert r_diag.status_code == 200
    assert r_diag.json()["is_arbitrage_free"] is True

    r_plot_html = client.get(f"/v1/surfaces/{surface_id}/plot?view=3d")
    assert r_plot_html.status_code == 200
    assert "plotly" in r_plot_html.text.lower()

    r_plot_json = client.get(f"/v1/surfaces/{surface_id}/plot?view=json")
    assert r_plot_json.status_code == 200
    assert "surface_3d_spec" in r_plot_json.json()

    # Unknown surface returns 404 with structured error code
    r_404 = client.get("/v1/surfaces/surf-does-not-exist")
    assert r_404.status_code == 404
    assert r_404.json()["error_code"] == "SURFACE_NOT_FOUND"

    # Metrics updated
    r_metrics = client.get("/metrics")
    assert r_metrics.status_code == 200
    assert r_metrics.json()["requests_total"] >= 1


def test_deterministic_rerun_and_bundle_reproducibility(tmp_path: Path) -> None:
    settings = EngineSettings(fixture_dir=FIXTURE_DIR, report_dir=tmp_path)
    svc1 = SurfaceEngineService(settings=settings)
    svc2 = SurfaceEngineService(settings=settings)

    res1 = svc1.build_from_fixture("clean", correlation_id="fixed-cid")
    res2 = svc2.build_from_fixture("clean", correlation_id="fixed-cid")

    assert res1.surface_id == res2.surface_id
    b1 = svc1.export_bundle(res1.surface_id, tmp_path / "run1", prefix="clean")
    b2 = svc2.export_bundle(res2.surface_id, tmp_path / "run2", prefix="clean")

    assert b1["payload_sha256"] == b2["payload_sha256"]
    bundle_data = json.loads(Path(b1["bundle_path"]).read_text(encoding="utf-8"))
    assert bundle_data["surface_id"] == res1.surface_id
    assert Path(b1["surface_3d_html_path"]).exists()
    assert Path(b1["smiles_2d_html_path"]).exists()
