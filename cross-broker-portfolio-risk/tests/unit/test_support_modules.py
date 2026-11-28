"""Money helpers, rendering, observability and settings."""

from __future__ import annotations

import json
import logging
from decimal import Decimal

import pytest

from cross_broker_risk.domain.money import money, money_from_float, ratio
from cross_broker_risk.errors import ErrorCode, RiskEngineError
from cross_broker_risk.services.config import load_risk_config, load_settings, load_stress_library
from cross_broker_risk.services.observability import (
    LOGGER_NAME,
    REDACTED,
    Metrics,
    configure_logging,
    log_event,
    redact,
)
from cross_broker_risk.services.render import format_inr

D = Decimal


# ---- money ----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [("1.005", "1.00"), ("1.015", "1.02"), ("1.025", "1.02"), ("-1.005", "-1.00"), ("2", "2.00")],
)
def test_money_uses_bankers_rounding_to_paise(raw, expected):
    assert str(money(D(raw))) == expected


def test_negative_zero_is_never_emitted():
    assert str(money(D("-0.001"))) == "0.00"
    assert str(ratio(D("-0.0000001"))) == "0.000000"
    assert str(money_from_float(-0.0)) == "0.00"


def test_money_from_float_does_not_inherit_binary_noise():
    assert money_from_float(0.1 + 0.2) == D("0.30")


@pytest.mark.parametrize(
    "amount, expected",
    [
        ("11615150.00", "₹1,16,15,150.00"),
        ("-603200.00", "-₹6,03,200.00"),
        ("999.5", "₹999.50"),
        ("1000", "₹1,000.00"),
        ("100000", "₹1,00,000.00"),
        ("0", "₹0.00"),
        (None, "unknown"),
    ],
)
def test_indian_digit_grouping(amount, expected):
    assert format_inr(amount) == expected


# ---- observability --------------------------------------------------------


def test_redaction_covers_identifiers_and_credentials_at_any_depth():
    cleaned = redact(
        {
            "report_id": "rr-1",
            "access_token": "abc",
            "account_alias": "zr-main",
            "nested": {"api_key": "k", "client-id": "AB1234", "count": 3},
            "Authorization": "Bearer x",
        }
    )
    assert cleaned == {
        "report_id": "rr-1",
        "access_token": REDACTED,
        "account_alias": REDACTED,
        "nested": {"api_key": REDACTED, "client-id": REDACTED, "count": 3},
        "Authorization": REDACTED,
    }


def test_log_events_are_json_with_correlation_id_and_redaction():
    logger = configure_logging("INFO")
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(logger.handlers[0].format(record))

    capture = Capture()
    logging.getLogger(LOGGER_NAME).addHandler(capture)
    try:
        # A placeholder that must be redacted, not a credential.
        fields = {"positions_valued": 3, "api_key": "leak"}  # pragma: allowlist secret
        log_event("unit_test_event", "corr-12345678", **fields)
    finally:
        logging.getLogger(LOGGER_NAME).removeHandler(capture)

    payload = json.loads(records[-1])
    assert payload["event"] == "unit_test_event"
    assert payload["correlation_id"] == "corr-12345678"
    assert payload["positions_valued"] == 3
    assert payload["api_key"] == REDACTED
    assert "leak" not in records[-1]


def test_metrics_counters_gauges_and_timings():
    metrics = Metrics()
    metrics.inc("reports", outcome="complete")
    metrics.inc("reports", 2, outcome="complete")
    metrics.inc("reports", outcome="partial")
    metrics.gauge("coverage", 0.5)
    metrics.observe("duration", 0.25)
    metrics.observe("duration", 0.75)

    assert metrics.counter("reports", outcome="complete") == 3
    assert metrics.counter("reports", outcome="failed") == 0
    snapshot = metrics.snapshot()
    assert {"name": "coverage", "labels": {}, "value": 0.5} in snapshot["gauges"]
    assert snapshot["timings"] == [
        {"name": "duration", "count": 2, "sum_seconds": 1.0, "max_seconds": 0.75}
    ]


# ---- settings -------------------------------------------------------------


def test_default_settings_are_fixture_mode_on_loopback():
    settings = load_settings({})
    assert settings.mode.value == "fixture"
    assert settings.api_host == "127.0.0.1"
    assert settings.fixture_root.name == "fixtures" and settings.fixture_root.is_absolute()


@pytest.mark.parametrize("mode", ["paper", "sandbox", "live_read_only"])
def test_unimplemented_modes_refuse_to_start(mode):
    with pytest.raises(RiskEngineError) as caught:
        load_settings({"TRADING_MODE": mode})
    assert caught.value.code is ErrorCode.CAPABILITY_MISSING


@pytest.mark.parametrize(
    "env",
    [
        {"TRADING_MODE": "live"},
        {"TRADING_MODE": "FIXTURE"},
        {"CBPR_API_PORT": "0"},
        {"CBPR_API_PORT": "http"},
        {"CBPR_API_PORT": "70000"},
        {"CBPR_LOG_LEVEL": "LOUD"},
    ],
)
def test_invalid_settings_are_rejected(env):
    with pytest.raises(RiskEngineError) as caught:
        load_settings(env)
    assert caught.value.code is ErrorCode.CONFIG_INVALID


def test_missing_or_malformed_config_files_are_config_errors(tmp_path):
    with pytest.raises(RiskEngineError) as missing:
        load_risk_config(tmp_path / "absent.json")
    assert missing.value.code is ErrorCode.CONFIG_INVALID

    bad = tmp_path / "bad.json"
    bad.write_text('{"schema_version": "cbpr.risk_config.v0"}', encoding="utf-8")
    with pytest.raises(RiskEngineError) as wrong_version:
        load_risk_config(bad)
    assert wrong_version.value.code is ErrorCode.CONFIG_INVALID

    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(RiskEngineError) as not_json:
        load_stress_library(bad)
    assert not_json.value.code is ErrorCode.CONFIG_INVALID


def test_shipped_configuration_loads(settings):
    config = load_risk_config(settings.config_path)
    library = load_stress_library(settings.stress_library_path)
    assert config.config.base_currency == "INR"
    assert len(config.sha256) == 64
    assert [s.scenario_id for s in library.scenarios] == [
        "SCN-EQ-DOWN-10",
        "SCN-EQ-UP-10",
        "SCN-FIN-DOWN-15",
    ]
