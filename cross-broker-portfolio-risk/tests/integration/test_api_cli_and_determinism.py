"""HTTP API, CLI, logging and rerun/restart behaviour."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from cross_broker_risk.services import cli
from cross_broker_risk.services.api import create_app
from cross_broker_risk.services.cli import build_engine
from cross_broker_risk.services.observability import LOGGER_NAME
from tests.conftest import provider_for


@pytest.fixture()
def client(settings):
    return TestClient(create_app(settings))


# ---- API ------------------------------------------------------------------


def test_health_reports_mode_and_no_write_capabilities(client):
    body = client.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["mode"] == "fixture"
    assert body["write_capabilities"] == []
    assert body["fixture_scenarios"] == 2


def test_scenarios_are_listed(client):
    assert client.get("/v1/scenarios").json() == {
        "mode": "fixture",
        "scenarios": ["baseline", "degraded"],
    }


def test_complete_report_over_http_matches_the_engine(client, baseline_report):
    response = client.get("/v1/risk-report", params={"scenario": "baseline"})
    assert response.status_code == 200
    assert response.headers["X-Report-Completeness"] == "COMPLETE"
    assert response.json() == baseline_report


def test_partial_report_is_served_with_an_explicit_marker(client):
    response = client.get("/v1/risk-report", params={"scenario": "degraded"})
    assert response.status_code == 200
    assert response.headers["X-Report-Completeness"] == "PARTIAL"
    assert response.json()["completeness"]["missing_accounts"] == 1


def test_default_scenario_is_baseline(client):
    assert client.get("/v1/risk-report").json()["scenario_id"] == "baseline"


@pytest.mark.parametrize("scenario", ["nope", "../baseline", "x" * 48])
def test_unknown_scenario_is_404_with_an_error_code(client, scenario):
    response = client.get("/v1/risk-report", params={"scenario": scenario})
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "INVALID_INPUT"
    assert scenario not in body["error"]["message"]
    assert body["correlation_id"] == response.headers["X-Correlation-ID"]


@pytest.mark.parametrize("scenario", ["a", "x" * 49])
def test_out_of_bounds_scenario_parameter_is_422(client, scenario):
    assert client.get("/v1/risk-report", params={"scenario": scenario}).status_code == 422


def test_well_formed_correlation_id_is_echoed_and_others_replaced(client):
    echoed = client.get("/healthz", headers={"X-Correlation-ID": "run-20261127-0001"})
    assert echoed.headers["X-Correlation-ID"] == "run-20261127-0001"

    replaced = client.get("/healthz", headers={"X-Correlation-ID": "bad id\twith spaces"})
    assert replaced.headers["X-Correlation-ID"] != "bad id\twith spaces"
    assert len(replaced.headers["X-Correlation-ID"]) == 32


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
@pytest.mark.parametrize("path", ["/v1/risk-report", "/v1/scenarios", "/healthz"])
def test_write_methods_are_not_allowed(client, method, path):
    assert getattr(client, method)(path).status_code == 405


def test_no_order_or_funds_routes_exist(client):
    for path in ("/v1/orders", "/v1/funds", "/v1/withdraw", "/orders"):
        assert client.get(path).status_code == 404
        assert client.post(path).status_code == 404


def test_metrics_count_reports_and_warnings(client):
    client.get("/v1/risk-report", params={"scenario": "baseline"})
    client.get("/v1/risk-report", params={"scenario": "degraded"})
    snapshot = client.get("/metrics").json()

    def counter(name, **labels):
        return sum(
            c["value"] for c in snapshot["counters"] if c["name"] == name and c["labels"] == labels
        )

    assert counter("risk_reports_total", outcome="complete") == 1
    assert counter("risk_reports_total", outcome="partial") == 1
    assert counter("report_warnings_total", code="PRICE_STALE") == 1
    assert counter("http_requests_total", path="/v1/risk-report", status="200") == 2
    assert any(t["name"] == "risk_report_duration_seconds" for t in snapshot["timings"])


def test_engine_failure_maps_to_an_http_error_with_the_engine_code(fixture_copy, settings):
    (fixture_copy / "market" / "quotes_baseline.v1.json").unlink()
    _, provider = provider_for(fixture_copy, settings)
    app = create_app(
        type(settings)(
            mode=settings.mode,
            fixture_root=provider.root,
            config_path=settings.config_path,
            stress_library_path=settings.stress_library_path,
            api_host=settings.api_host,
            api_port=settings.api_port,
            log_level=settings.log_level,
        )
    )
    response = TestClient(app).get("/v1/risk-report", params={"scenario": "baseline"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SOURCE_UNAVAILABLE"


# ---- rerun and restart ----------------------------------------------------


@pytest.mark.parametrize("scenario", ["baseline", "degraded"])
def test_rerun_and_restart_produce_byte_identical_reports(scenario, settings):
    engine, provider = build_engine(settings)
    first = json.dumps(engine.run(provider.load(scenario)), sort_keys=True)
    rerun = json.dumps(engine.run(provider.load(scenario)), sort_keys=True)

    restarted_engine, restarted_provider = build_engine(settings)  # fresh process state
    restarted = json.dumps(restarted_engine.run(restarted_provider.load(scenario)), sort_keys=True)
    assert first == rerun == restarted


def test_report_id_is_stable_and_changes_with_the_inputs(
    baseline_report, degraded_report, fixture_copy, settings
):
    assert baseline_report["report_id"] != degraded_report["report_id"]

    engine, provider = provider_for(fixture_copy, settings)
    assert engine.run(provider.load("baseline"))["report_id"] == baseline_report["report_id"]

    quotes = fixture_copy / "market" / "quotes_baseline.v1.json"
    quotes.write_text(quotes.read_text("utf-8").replace('"1500.00"', '"1500.05"', 1), "utf-8")
    assert engine.run(provider.load("baseline"))["report_id"] != baseline_report["report_id"]


def test_correlation_id_does_not_change_the_report(settings, baseline_report):
    engine, provider = build_engine(settings)
    assert engine.run(provider.load("baseline"), "corr-aaaaaaaa") == baseline_report


# ---- CLI ------------------------------------------------------------------


@pytest.fixture()
def clean_env(monkeypatch):
    for name in (
        "TRADING_MODE",
        "CBPR_FIXTURE_ROOT",
        "CBPR_CONFIG_PATH",
        "CBPR_STRESS_LIBRARY_PATH",
        "CBPR_API_HOST",
        "CBPR_API_PORT",
        "CBPR_LOG_LEVEL",
    ):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_cli_report_writes_the_machine_readable_report(
    clean_env, tmp_path, capsys, baseline_report
):
    assert cli.main(["report", "--scenario", "baseline", "--out", str(tmp_path)]) == 0
    written = json.loads((tmp_path / "risk_report.baseline.json").read_text("utf-8"))
    assert written == baseline_report
    out = capsys.readouterr().out
    assert "baseline: COMPLETE (3/3 accounts complete" in out


def test_cli_demo_shows_both_the_normal_and_the_failure_scenario(clean_env, capsys):
    assert cli.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "COMPLETE" in out and "PARTIAL" in out
    assert "SOURCE_UNAVAILABLE" in out and "PRICE_STALE" in out
    assert "₹1,16,15,150.00" in out  # baseline gross notional


def test_cli_fails_closed_on_an_unimplemented_mode(clean_env, tmp_path, capsys):
    clean_env.setenv("TRADING_MODE", "live_read_only")
    assert cli.main(["report", "--out", str(tmp_path)]) == 2
    assert "CAPABILITY_MISSING" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_cli_unknown_scenario_exits_non_zero_without_output(clean_env, tmp_path, capsys):
    assert cli.main(["report", "--scenario", "missing", "--out", str(tmp_path)]) == 2
    assert "SOURCE_UNAVAILABLE" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_cli_honours_an_alternative_fixture_root(clean_env, fixture_copy, tmp_path):
    (fixture_copy / "brokers" / "upstox_ux-main.v1.json").unlink()
    clean_env.setenv("CBPR_FIXTURE_ROOT", str(fixture_copy))
    assert cli.main(["report", "--out", str(tmp_path)]) == 0
    report = json.loads((tmp_path / "risk_report.baseline.json").read_text("utf-8"))
    missing = [a["broker"] for a in report["accounts"] if a["status"] == "MISSING"]
    assert missing == ["upstox"]


# ---- logging --------------------------------------------------------------


def test_logs_carry_a_correlation_id_and_no_account_identifiers(settings):
    lines: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage() + " " + json.dumps(getattr(record, "fields", {})))

    engine, provider = build_engine(settings)
    handler = Capture()
    logger = logging.getLogger(LOGGER_NAME)
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        engine.run(provider.load("degraded"), "corr-logtest-01")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)

    text = "\n".join(lines)
    assert lines, "the pipeline should log its outcome"
    assert "corr-logtest-01" in text
    for alias in ("zr-main", "ux-main", "dh-main"):
        assert alias not in text
