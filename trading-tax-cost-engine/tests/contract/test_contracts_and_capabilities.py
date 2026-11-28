"""Contract tests verifying v1 schemas, instrument-master compatibility, and fail-closed boundaries."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from tax_cost_engine.adapters.broker_adapter import BrokerCapabilityGuard
from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.adapters.fixture_provider import FixtureProvider
from tax_cost_engine.adapters.instrument_master import InstrumentMasterAdapter
from tax_cost_engine.domain.errors import (
    CapabilityMissingError,
    ErrorCode,
    PermissionDeniedError,
    StaleInputError,
)
from tax_cost_engine.domain.models import Exchange, ExecutionMode

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = PROJECT_ROOT / "fixtures"


def test_source_register_and_schedule_contract_schema_versions() -> None:
    provider = FixtureProvider(FIXTURES)
    register, meta = provider.load_source_register(as_of_ist=date(2026, 11, 28))
    schedules, _ = provider.load_fee_schedules()

    assert register.schema_version == "1.0.0"
    assert meta["entry_count"] >= 10
    assert meta["stale_source_ids"] == []
    source_ids = {e.source_id for e in register.entries}

    for sched in schedules:
        assert sched.schema_version == "1.0.0"
        assert sched.source in source_ids
        # JSON serialization must keep Decimal rates as strings (never float)
        dumped = json.loads(sched.model_dump_json())
        if dumped["stt_rate"] is not None:
            assert isinstance(dumped["stt_rate"], str)


def test_stale_source_register_raises_stale_input_when_enforced() -> None:
    provider = FixtureProvider(FIXTURES, max_source_age_days=30)
    with pytest.raises(StaleInputError) as exc_info:
        provider.load_source_register(as_of_ist=date(2027, 6, 1), enforce_freshness=True)
    assert exc_info.value.code == ErrorCode.STALE_INPUT


@pytest.mark.parametrize("mode", ["paper", "sandbox", "live_read_only"])
def test_non_fixture_trading_modes_fail_closed(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("TRADING_MODE", mode)
    with pytest.raises(CapabilityMissingError) as exc_info:
        EngineConfig.from_env(project_root=PROJECT_ROOT)
    assert exc_info.value.code == ErrorCode.CAPABILITY_MISSING


def test_broker_capability_guard_enforces_read_only_and_fixture_only() -> None:
    guard = BrokerCapabilityGuard()
    all_caps = guard.list_capabilities()
    assert all_caps["execution_mode"] == "fixture"
    assert len(all_caps["brokers"]) == 4

    for b in all_caps["brokers"]:
        assert b["live_api_verified"] is False
        assert b["write_actions_allowed"] is False

    with pytest.raises(CapabilityMissingError) as fetch_exc:
        guard.fetch_live_tradebook("zerodha", ExecutionMode.LIVE_READ_ONLY)
    assert fetch_exc.value.code == ErrorCode.CAPABILITY_MISSING

    with pytest.raises(PermissionDeniedError) as write_exc:
        guard.execute_broker_write("groww", "place_order")
    assert write_exc.value.code == ErrorCode.PERMISSION_DENIED


def test_instrument_master_adapter_supports_local_and_upstream_fixtures() -> None:
    local_instruments, _ = FixtureProvider(FIXTURES).load_instruments()
    upstream_manifest = (
        PROJECT_ROOT.parent
        / "instrument-master-service"
        / "fixtures"
        / "2026-11-27"
        / "manifest.json"
    )
    adapter = InstrumentMasterAdapter(local_instruments, upstream_manifest_path=upstream_manifest)

    lotus = adapter.resolve_by_id("im1:NSE:CASH:EQ:isin-INE0SYNLT001")
    assert lotus.symbol == "LOTUSFIX"
    assert lotus.isin == "INE0SYNLT001"
    if upstream_manifest.is_file():
        assert adapter.status["upstream_available"] is True
        # NEWFIX comes from upstream instrument-master-service zerodha.csv fixture
        newfix = adapter.resolve_by_symbol("NEWFIX", Exchange.NSE)
        assert newfix.symbol == "NEWFIX"
    else:
        assert adapter.status["upstream_available"] is False
