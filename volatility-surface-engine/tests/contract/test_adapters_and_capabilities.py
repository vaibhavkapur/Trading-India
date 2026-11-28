"""Contract tests for fixture schema compatibility and provider capability enforcement."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from india_vol_surface.adapters.base import PROVIDER_CAPABILITY_MATRIX
from india_vol_surface.adapters.fixture_adapter import (
    FixtureInstrumentMasterAdapter,
    FixtureMarketDataAdapter,
)
from india_vol_surface.adapters.provider_adapter import ReadOnlyProviderAdapter
from india_vol_surface.config import EngineSettings, ExecutionMode
from india_vol_surface.errors import (
    ErrorCode,
    InvalidInputError,
    MissingCapabilityError,
    PermissionDeniedError,
    SourceUnavailableError,
)

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "v1"


def test_fixture_schema_version_mismatch_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "instruments.json"
    bad.write_text(
        json.dumps({"schema_version": "vse.india/v99", "contracts": []}), encoding="utf-8"
    )
    adapter = FixtureInstrumentMasterAdapter(tmp_path)
    with pytest.raises(InvalidInputError) as exc_info:
        adapter.load_instruments()
    assert exc_info.value.code == ErrorCode.INVALID_INPUT


def test_missing_fixture_raises_source_unavailable(tmp_path: Path) -> None:
    adapter = FixtureMarketDataAdapter(tmp_path)
    with pytest.raises(SourceUnavailableError) as exc_info:
        adapter.load_chain_snapshot(scenario="clean")
    assert exc_info.value.code == ErrorCode.SOURCE_UNAVAILABLE


def test_provider_write_tools_permanently_blocked() -> None:
    for provider in PROVIDER_CAPABILITY_MATRIX:
        assert PROVIDER_CAPABILITY_MATRIX[provider].write_tools_blocked is True
        assert PROVIDER_CAPABILITY_MATRIX[provider].verified_against_live_broker is False

    settings = EngineSettings(provider_name="upstox")
    adapter = ReadOnlyProviderAdapter(settings)
    with pytest.raises(PermissionDeniedError) as exc_info:
        adapter.place_order(symbol="NIFTY", qty=75)
    assert exc_info.value.code == ErrorCode.PERMISSION_DENIED


def test_sandbox_option_chain_explicitly_reports_missing_capability() -> None:
    settings = EngineSettings(
        trading_mode=ExecutionMode.SANDBOX,
        provider_name="upstox",
        provider_access_token="synthetic-sandbox-token",
    )
    adapter = ReadOnlyProviderAdapter(settings)
    with pytest.raises(MissingCapabilityError) as exc_info:
        adapter.fetch_option_chain("https://api-sandbox.upstox.com/v2/option/chain")
    assert exc_info.value.code == ErrorCode.MISSING_CAPABILITY


def test_non_allowlisted_host_rejected() -> None:
    settings = EngineSettings(
        trading_mode=ExecutionMode.LIVE_READ_ONLY,
        provider_name="upstox",
        provider_api_key="synthetic-key",
        provider_access_token="synthetic-token",
        live_read_only_consent=True,
    )
    adapter = ReadOnlyProviderAdapter(settings)
    with pytest.raises(PermissionDeniedError):
        adapter.fetch_option_chain("https://untrusted.example.com/v2/option/chain")


def test_read_only_adapter_bounded_retry_with_mock_transport() -> None:
    clean_payload = json.loads((FIXTURE_DIR / "nifty_clean_chain.json").read_text(encoding="utf-8"))
    attempts = {"count": 0}

    def flaky_transport(url: str, headers: Mapping[str, str], timeout: float) -> Mapping[str, Any]:
        attempts["count"] += 1
        assert url == "https://api.upstox.com/v2/option/chain"
        assert timeout == 2.0
        if attempts["count"] == 1:
            raise TimeoutError("transient read timeout")
        return clean_payload

    settings = EngineSettings(
        trading_mode=ExecutionMode.LIVE_READ_ONLY,
        provider_name="upstox",
        provider_api_key="synthetic-key",
        provider_access_token="synthetic-token",
        live_read_only_consent=True,
        http_timeout_seconds=2.0,
        http_max_retries=2,
    )
    adapter = ReadOnlyProviderAdapter(settings, transport=flaky_transport)
    snap = adapter.fetch_option_chain("https://api.upstox.com/v2/option/chain")
    assert attempts["count"] == 2
    assert snap.snapshot_id == "snap-nifty-clean-20261127"
