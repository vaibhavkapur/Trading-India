"""Contract tests for schema compatibility, sibling adapters, and read-only boundary guards."""

from __future__ import annotations

from datetime import UTC, date, datetime

import httpx
import pytest

from portfolio_intel.adapters.fixture_provider import (
    translate_cbpr_snapshot,
    translate_mcp_gateway_fixture,
)
from portfolio_intel.adapters.live_guard import ReadOnlyTransportGuard
from portfolio_intel.config import Settings
from portfolio_intel.domain.models import SCHEMA_VERSIONS, BrokerName
from portfolio_intel.domain.normalization import normalize_account_snapshot
from portfolio_intel.errors import CapabilityError, ErrorCode


def test_read_only_guard_denies_write_operations_and_unallowlisted_hosts() -> None:
    guard = ReadOnlyTransportGuard(settings=Settings())

    for forbidden_op in (
        "place_order",
        "modify_order",
        "cancel_order",
        "transfer_funds",
        "withdraw_funds",
        "pledge_shares",
    ):
        with pytest.raises(CapabilityError) as exc:
            guard.assert_operation_allowed(forbidden_op)
        assert exc.value.code == ErrorCode.WRITE_OPERATION_DENIED

    with pytest.raises(CapabilityError) as exc_unsup:
        guard.assert_operation_allowed("some_unknown_tool")
    assert exc_unsup.value.code == ErrorCode.UNSUPPORTED_CAPABILITY

    with pytest.raises(CapabilityError) as exc_host:
        guard.assert_host_allowlisted("https://evil.example.com/holdings")
    assert exc_host.value.code == ErrorCode.HOST_NOT_ALLOWLISTED

    with pytest.raises(CapabilityError) as exc_http:
        guard.assert_host_allowlisted("http://api.kite.trade/holdings")
    assert exc_http.value.code == ErrorCode.HOST_NOT_ALLOWLISTED

    assert (
        guard.assert_host_allowlisted("https://api.kite.trade/portfolio/holdings")
        == "api.kite.trade"
    )


def test_live_guard_bounded_retry_on_mock_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZERODHA_API_TOKEN", "synthetic-test-token")
    settings = Settings(
        trading_mode="live_read_only",
        live_consent_granted=True,
        http_max_retries=2,
    )
    guard = ReadOnlyTransportGuard(settings=settings)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, json={"status": "error"})
        return httpx.Response(200, json={"status": "success", "data": []})

    result = guard.safe_get_json(
        broker=BrokerName.ZERODHA,
        operation="get_holdings",
        url="https://api.kite.trade/portfolio/holdings",
        transport=httpx.MockTransport(handler),
    )
    assert result["status"] == "success"
    assert calls["n"] == 2


def test_sibling_cbpr_snapshot_contract_translation() -> None:
    cbpr_payload = {
        "schema_version": "cbpr.broker_snapshot.v1",
        "snapshot_id": "zerodha-zr-main-20261127T0930Z",
        "broker": "zerodha",
        "account_alias": "zr-main",
        "mode": "fixture",
        "source": "fixture:multi-broker-mcp-gateway",
        "as_of": "2026-11-27T09:29:00Z",
        "ingested_at": "2026-11-27T09:29:02Z",
        "status": "OK",
        "holdings": [
            {"instrument_id": "NSE:EQ:SYNBANK", "free_quantity": 200, "pledged_quantity": 100}
        ],
        "positions": [
            {
                "instrument_id": "NSE:FUT:SYN50:2026-12-29",
                "quantity": 100,
                "quantity_unit": "UNITS",
                "reported_lot_size": 50,
            }
        ],
    }
    translated = translate_cbpr_snapshot(cbpr_payload, effective_date=date(2026, 11, 27))
    assert translated["schema_version"] == SCHEMA_VERSIONS["account_snapshot"]
    snap = normalize_account_snapshot(
        translated, ingested_at=datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    )
    assert snap.available is True
    assert len(snap.holdings) == 1
    assert snap.holdings[0].average_cost_inr is None  # not coerced to 0
    assert len(snap.positions) == 1


def test_sibling_mcp_gateway_fixture_translation() -> None:
    mcp_payload = {
        "schema_version": "fixture/v1",
        "now": "2026-11-27T09:31:00Z",
        "accounts": [
            {
                "ref": "zerodha:demo",
                "as_of": "2026-11-27T09:30:40Z",
                "observed_at": "2026-11-27T09:30:45Z",
                "datasets": {
                    "holdings": [
                        {
                            "instrument": "im1:NSE:CASH:EQ:SYNBANK:::",
                            "quantity_shares": 12,
                            "average_price_inr": "1400.00",
                        }
                    ],
                    "funds": [{"available_cash_inr": "12450.70"}],
                },
            }
        ],
    }
    translated = translate_mcp_gateway_fixture(mcp_payload)
    assert len(translated) == 1
    snap = normalize_account_snapshot(
        translated[0], ingested_at=datetime(2026, 11, 27, 9, 31, tzinfo=UTC)
    )
    assert snap.cash is not None
    assert str(snap.cash.available_cash_inr) == "12450.70"
