"""Contract tests for fixture schema compatibility, error codes, and broker capability boundaries."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from stat_arb.adapters.base import ProviderConfig
from stat_arb.adapters.broker_stub import (
    ALLOWED_HOSTS_BY_PROVIDER,
    BROKER_CAPABILITY_MATRIX,
    ReadOnlyBrokerStub,
)
from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures
from stat_arb.errors import ErrorCode, StatArbError
from stat_arb.observability import StructuredLogger

pytestmark = pytest.mark.contract


def test_fixture_adapter_rejects_missing_dir_bad_schema_tampered_checksum_and_stale_date(
    tmp_path: Path,
) -> None:
    with pytest.raises(StatArbError) as missing_exc:
        DuckDBFixtureAdapter(tmp_path / "does_not_exist")
    assert missing_exc.value.code == ErrorCode.SOURCE_UNAVAILABLE

    fdir = tmp_path / "fx"
    generate_synthetic_fixtures(fdir, seed=101, num_trading_days=120)

    # Stale date rejection
    adapter = DuckDBFixtureAdapter(fdir)
    try:
        with pytest.raises(StatArbError) as stale_exc:
            adapter.get_instruments(date(2035, 1, 1))
        assert stale_exc.value.code == ErrorCode.STALE_INPUT
    finally:
        adapter.close()

    # Tampered parquet checksum detection
    bars_path = fdir / "bars.parquet"
    original_bytes = bars_path.read_bytes()
    bars_path.write_bytes(original_bytes + b"tamper")
    with pytest.raises(StatArbError) as checksum_exc:
        DuckDBFixtureAdapter(fdir, verify_checksums=True)
    assert checksum_exc.value.code == ErrorCode.INVALID_INPUT
    bars_path.write_bytes(original_bytes)

    # Schema version mismatch detection
    manifest_path = fdir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = "0.0.1"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(StatArbError) as ver_exc:
        DuckDBFixtureAdapter(fdir)
    assert ver_exc.value.code == ErrorCode.SCHEMA_VERSION_MISMATCH


def test_broker_stub_enforces_host_allowlist_consent_capabilities_and_blocks_writes() -> None:
    # Unlisted host refused
    bad_host_cfg = ProviderConfig(
        provider_name="zerodha",
        base_url="https://evil.example.com",
        allowed_hosts=ALLOWED_HOSTS_BY_PROVIDER["zerodha"],
    )
    with pytest.raises(StatArbError) as host_exc:
        ReadOnlyBrokerStub(bad_host_cfg)
    assert host_exc.value.code == ErrorCode.PERMISSION_DENIED

    # Fail-closed without explicit consent / credentials
    log = StructuredLogger("test_broker_contract")
    stub = ReadOnlyBrokerStub(
        ProviderConfig(
            provider_name="groww",
            base_url="https://api.groww.in",
            allowed_hosts=ALLOWED_HOSTS_BY_PROVIDER["groww"],
            api_key="dummy_key_value",
            access_token="dummy_token_value",
            explicit_consent=False,
        ),
        logger=log,
    )
    # Secrets redacted in init log
    assert log.records[0]["fields"]["api_key"] == "[REDACTED]"
    assert log.records[0]["fields"]["access_token"] == "[REDACTED]"

    with pytest.raises(StatArbError) as consent_exc:
        stub.fetch_historical_bars("BANK_ALPHA", date(2025, 1, 1), date(2025, 1, 10))
    assert consent_exc.value.code == ErrorCode.PERMISSION_DENIED

    # Unsupported capability (groww historical_eod = False)
    stub_consented = ReadOnlyBrokerStub(
        ProviderConfig(
            provider_name="groww",
            base_url="https://api.groww.in",
            allowed_hosts=ALLOWED_HOSTS_BY_PROVIDER["groww"],
            api_key="dummy_key",
            access_token="dummy_token",
            explicit_consent=True,
        )
    )
    with pytest.raises(StatArbError) as cap_exc:
        stub_consented.fetch_historical_bars("BANK_ALPHA", date(2025, 1, 1), date(2025, 1, 10))
    assert cap_exc.value.code == ErrorCode.MISSING_CAPABILITY

    with pytest.raises(StatArbError) as slbm_exc:
        stub_consented.fetch_slbm_borrow("BANK_ALPHA", date(2025, 1, 10))
    assert slbm_exc.value.code == ErrorCode.MISSING_CAPABILITY

    # Write calls unconditionally blocked
    with pytest.raises(StatArbError) as write_exc:
        stub_consented.place_order({"symbol": "BANK_ALPHA", "qty": 10})
    assert write_exc.value.code == ErrorCode.UNSAFE_WRITE_BLOCKED

    # No broker in matrix enables live execution
    assert all(not cap.supports_live_execution for cap in BROKER_CAPABILITY_MATRIX.values())
