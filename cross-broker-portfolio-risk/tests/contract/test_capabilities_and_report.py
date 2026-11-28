"""Unsupported-capability behaviour and the risk report's own contract."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from scripts import generate_fixtures

from cross_broker_risk.domain.models import TradingMode
from cross_broker_risk.errors import ErrorCode, RiskEngineError
from cross_broker_risk.services.api import create_app
from cross_broker_risk.services.report import RISK_REPORT_V1
from tests.conftest import FIXTURE_ROOT, provider_for

# ---- capabilities ---------------------------------------------------------


@pytest.mark.parametrize("mode", ["paper", "sandbox", "live_read_only"])
def test_scenario_declaring_an_unimplemented_mode_is_refused(mode, fixture_copy, settings):
    manifest = fixture_copy / "scenarios" / "baseline" / "manifest.json"
    document = json.loads(manifest.read_text("utf-8"))
    document["mode"] = mode
    manifest.write_text(json.dumps(document), "utf-8")

    _, provider = provider_for(fixture_copy, settings)
    with pytest.raises(RiskEngineError) as caught:
        provider.load("baseline")
    assert caught.value.code is ErrorCode.CAPABILITY_MISSING


def test_engine_refuses_inputs_from_an_unimplemented_mode(engine, provider):
    inputs = dataclasses.replace(provider.load("baseline"), mode=TradingMode.LIVE_READ_ONLY)
    with pytest.raises(RiskEngineError) as caught:
        engine.run(inputs)
    assert caught.value.code is ErrorCode.CAPABILITY_MISSING
    assert engine.metrics.counter("risk_reports_total", outcome="failed") == 1
    assert engine.metrics.counter("risk_report_failures_total", code="CAPABILITY_MISSING") == 1


def test_snapshot_from_another_mode_is_dropped_and_the_aggregate_is_partial(fixture_copy, settings):
    path = fixture_copy / "brokers" / "dhan_dh-main.v1.json"
    document = json.loads(path.read_text("utf-8"))
    document["mode"] = "live_read_only"
    path.write_text(json.dumps(document), "utf-8")

    engine, provider = provider_for(fixture_copy, settings)
    report = engine.run(provider.load("baseline"))
    dhan = next(a for a in report["accounts"] if a["broker"] == "dhan")
    assert dhan["status"] == "MISSING" and dhan["reasons"] == ["CAPABILITY_MISSING"]
    assert report["completeness"]["status"] == "PARTIAL"


def test_api_exposes_no_write_capability(settings):
    app = create_app(settings)
    methods = set()
    for route in app.routes:
        methods |= set(getattr(route, "methods", None) or ())
    assert methods <= {"GET", "HEAD"}


# ---- report contract ------------------------------------------------------

TOP_LEVEL_KEYS = [
    "schema_version",
    "report_id",
    "engine_version",
    "mode",
    "scenario_id",
    "base_currency",
    "valuation_time",
    "valuation_time_ist",
    "completeness",
    "freshness",
    "accounts",
    "positions",
    "rejected_positions",
    "exposure",
    "stress",
    "limits",
    "historical_risk",
    "warnings",
    "inputs",
    "config",
    "assumptions",
]


def walk(node: Any, path: str = "$"):
    yield path, node
    if isinstance(node, dict):
        for key, value in node.items():
            yield from walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk(value, f"{path}[{index}]")


@pytest.mark.parametrize("name", ["baseline_report", "degraded_report"])
def test_report_shape_and_identity(name, request):
    report = request.getfixturevalue(name)
    assert list(report) == TOP_LEVEL_KEYS
    assert report["schema_version"] == RISK_REPORT_V1
    assert report["mode"] == "fixture" and report["base_currency"] == "INR"
    assert report["report_id"].startswith("rr-") and len(report["report_id"]) == 19
    assert report["valuation_time"] == "2026-11-27T09:30:00Z"
    assert report["valuation_time_ist"] == "2026-11-27T15:00:00+05:30"


@pytest.mark.parametrize("name", ["baseline_report", "degraded_report"])
def test_report_contains_no_floats_and_is_json_serialisable(name, request):
    report = request.getfixturevalue(name)
    floats = [path for path, value in walk(report) if isinstance(value, float)]
    assert floats == [], "money and ratios must be decimal strings"
    assert json.loads(json.dumps(report)) == report


@pytest.mark.parametrize("name", ["baseline_report", "degraded_report"])
def test_money_fields_are_paise_strings(name, request):
    report = request.getfixturevalue(name)
    exposure = report["exposure"]
    for key in ("gross_notional", "net_notional", "net_delta_exposure"):
        whole, _, fraction = exposure[key].partition(".")
        assert whole.lstrip("-").isdigit() and len(fraction) == 2


def test_report_carries_provenance_for_every_input(baseline_report):
    kinds = [document["kind"] for document in baseline_report["inputs"]]
    assert kinds.count("broker_snapshot") == 3
    assert {"manifest", "instrument_master", "quotes", "sector_map", "price_history"} <= set(kinds)
    for document in baseline_report["inputs"]:
        assert len(document["sha256"]) == 64
    snapshot = next(d for d in baseline_report["inputs"] if d["kind"] == "broker_snapshot")
    assert snapshot["source"] == "fixture:multi-broker-mcp-gateway"
    assert snapshot["effective"].endswith("Z") and snapshot["ingested_at"].endswith("Z")


def test_report_exports_assumptions_and_config_identity(baseline_report):
    ids = [a["id"] for a in baseline_report["assumptions"]]
    assert ids == sorted(ids, key=lambda i: int(i[1:].split("-")[0]))
    assert len(ids) == 10 and all(a["text"] for a in baseline_report["assumptions"])
    assert baseline_report["config"]["config_id"] == "fixture-default-v1"
    assert any("0.065" in a["text"] for a in baseline_report["assumptions"])


def test_unknown_values_are_null_not_zero(baseline_report):
    future = next(p for p in baseline_report["positions"] if p["kind"] == "FUTURE")
    assert future["market_value"] is None
    pharma = next(p for p in baseline_report["positions"] if "SYNPHAR" in p["instrument_id"])
    assert pharma["value_uncertainty"] is None
    assert "UNCERTAINTY_UNKNOWN" in pharma["flags"]


def test_every_warning_and_error_code_in_a_report_is_a_defined_code(degraded_report):
    defined = {code.value for code in ErrorCode}
    for warning in degraded_report["warnings"]:
        assert warning["code"] in defined
    for account in degraded_report["accounts"]:
        assert set(account["reasons"]) <= defined


# ---- fixtures -------------------------------------------------------------


def test_committed_fixtures_match_the_generator():
    for relative, content in generate_fixtures.build_all().items():
        committed = (FIXTURE_ROOT / relative).read_text(encoding="utf-8")
        assert committed == content, f"fixtures/{relative} is out of date; run `make fixtures`"


def test_fixtures_are_synthetic_and_carry_no_credentials():
    for path in FIXTURE_ROOT.rglob("*.json"):
        text = path.read_text(encoding="utf-8").lower()
        for forbidden in ("access_token", "api_key", "api_secret", "password", "totp"):
            assert forbidden not in text, f"{path.name} mentions {forbidden}"
