"""Unit tests for fail-closed configuration, secret redaction, and observability metrics."""

from __future__ import annotations

import pytest

from india_vol_surface.config import EngineSettings, ExecutionMode
from india_vol_surface.errors import ConfigurationError, PermissionDeniedError
from india_vol_surface.observability import MetricsRegistry, redact_value


def test_live_execution_mode_rejected() -> None:
    with pytest.raises(ConfigurationError, match="Live execution mode is prohibited"):
        EngineSettings.from_env({"TRADING_MODE": "live"})


def test_live_read_only_fails_closed_without_consent_and_creds() -> None:
    with pytest.raises(PermissionDeniedError):
        EngineSettings.from_env(
            {
                "TRADING_MODE": "live_read_only",
                "VSE_PROVIDER_NAME": "upstox",
                "VSE_LIVE_READ_ONLY_CONSENT": "false",
            }
        )
    with pytest.raises(PermissionDeniedError):
        EngineSettings.from_env(
            {
                "TRADING_MODE": "live_read_only",
                "VSE_PROVIDER_NAME": "upstox",
                "VSE_LIVE_READ_ONLY_CONSENT": "true",
            }
        )


def test_redaction_strips_tokens_and_account_ids() -> None:
    fake_tok_a = "Bearer " + "a" * 28
    fake_tok_b = "Bearer " + "b" * 28
    payload = {
        "authorization": fake_tok_a,
        "account_id": "ACC999",
        "nested": {"api_key": "k-123", "note": f"Header {fake_tok_b}"},
        "safe": "NSE:NIFTY",
    }
    redacted = redact_value(payload)
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["account_id"] == "[REDACTED]"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert "[REDACTED]" in redacted["nested"]["note"]
    assert redacted["safe"] == "NSE:NIFTY"


def test_settings_redacted_summary_masks_secrets() -> None:
    settings = EngineSettings(
        trading_mode=ExecutionMode.LIVE_READ_ONLY,
        provider_name="upstox",
        provider_api_key="dummy-key",
        provider_access_token="dummy-token",
        live_read_only_consent=True,
    )
    settings.validate()
    summary = settings.redacted_summary()
    assert summary["provider_api_key"] == "[REDACTED]"
    assert summary["provider_access_token"] == "[REDACTED]"


def test_metrics_registry_tracks_counts_and_flags() -> None:
    reg = MetricsRegistry()
    reg.record_request(
        duration_ms=12.5,
        success=True,
        source_freshness_seconds=2.0,
        quote_coverage_ratio=0.95,
    )
    reg.record_request(duration_ms=4.0, success=False, error_code="INVALID_INPUT")
    reg.record_correctness_flag("arbitrage_violation", 3)
    snap = reg.snapshot()
    assert snap["requests_total"] == 2
    assert snap["success_total"] == 1
    assert snap["failure_total"] == 1
    assert snap["failures_by_code"]["INVALID_INPUT"] == 1
    assert snap["correctness_flags"]["arbitrage_violation"] == 3
    assert snap["quote_coverage_ratio"] == 0.95
