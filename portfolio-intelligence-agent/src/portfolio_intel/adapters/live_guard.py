"""Fail-closed read-only guard for optional live broker adapters.

This agent is strictly read-only. Any write/order/payout operation is denied at the
transport boundary with ``WRITE_OPERATION_DENIED`` before any network call is attempted.
Live broker integrations remain unverified until explicitly configured with consent,
credentials, and allowlisted official hosts.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from portfolio_intel.config import Settings
from portfolio_intel.domain.models import BrokerName
from portfolio_intel.errors import AdapterError, CapabilityError, ErrorCode

FORBIDDEN_OPERATIONS = frozenset(
    {
        "place_order",
        "modify_order",
        "cancel_order",
        "place_gtt",
        "modify_gtt",
        "cancel_gtt",
        "transfer_funds",
        "withdraw_funds",
        "add_funds",
        "pledge_shares",
        "unpledge_shares",
        "convert_position",
        "exit_all_positions",
    }
)

ALLOWED_READ_OPERATIONS = frozenset(
    {
        "get_holdings",
        "get_positions",
        "get_funds",
        "get_quotes",
        "get_instruments",
        "analyze_portfolio",
        "explain_portfolio",
    }
)

BROKER_TOKEN_ENV_VARS: dict[BrokerName, str] = {
    BrokerName.ZERODHA: "ZERODHA_API_TOKEN",
    BrokerName.GROWW: "GROWW_API_TOKEN",
    BrokerName.UPSTOX: "UPSTOX_API_TOKEN",
    BrokerName.DHAN: "DHAN_API_TOKEN",
}

# Dated capability matrix (28 November 2026) — read-only scope only.
BROKER_CAPABILITY_MATRIX: dict[str, dict[str, Any]] = {
    "zerodha": {
        "official_host": "api.kite.trade",
        "read_holdings": True,
        "read_positions": True,
        "read_funds": True,
        "write_tools_blocked": True,
        "live_verified": False,
        "notes": "Requires Kite Connect subscription and user-mediated OAuth session.",
    },
    "groww": {
        "official_host": "api.groww.in",
        "read_holdings": True,
        "read_positions": True,
        "read_funds": True,
        "write_tools_blocked": True,
        "live_verified": False,
        "notes": "Groww MCP includes write tools; strictly denied at transport boundary.",
    },
    "upstox": {
        "official_host": "api.upstox.com",
        "read_holdings": True,
        "read_positions": True,
        "read_funds": True,
        "write_tools_blocked": True,
        "live_verified": False,
        "notes": "Read-only portfolio endpoints; sandbox exists for order flows (unused here).",
    },
    "dhan": {
        "official_host": "api.dhan.co",
        "read_holdings": True,
        "read_positions": True,
        "read_funds": True,
        "write_tools_blocked": True,
        "live_verified": False,
        "notes": "DhanHQ MCP includes write tools; strictly denied at transport boundary.",
    },
}


@dataclass(frozen=True)
class ReadOnlyTransportGuard:
    """Enforces read-only capability, consent, host allowlist, credentials, and bounded retries."""

    settings: Settings

    def assert_operation_allowed(self, operation: str) -> None:
        normalized = operation.strip().lower()
        if normalized in FORBIDDEN_OPERATIONS or any(
            kw in normalized
            for kw in ("order", "withdraw", "transfer", "payout", "trade", "buy", "sell")
        ):
            raise CapabilityError(
                ErrorCode.WRITE_OPERATION_DENIED,
                f"Operation '{operation}' is denied: agent is strictly read-only.",
                details={"operation": operation},
            )
        if normalized not in ALLOWED_READ_OPERATIONS:
            raise CapabilityError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                f"Unsupported operation '{operation}'. Allowed read operations: "
                f"{sorted(ALLOWED_READ_OPERATIONS)}.",
                details={"operation": operation},
            )

    def assert_host_allowlisted(self, url: str) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise CapabilityError(
                ErrorCode.HOST_NOT_ALLOWLISTED,
                f"Only HTTPS URLs to allowlisted hosts are permitted; rejected '{url}'.",
            )
        host = parsed.hostname.lower()
        if host not in self.settings.allowed_hosts:
            raise CapabilityError(
                ErrorCode.HOST_NOT_ALLOWLISTED,
                f"Host '{host}' is not in PIA_ALLOWED_HOSTS.",
                details={"host": host},
            )
        return host

    def require_live_credentials(self, broker: BrokerName) -> str:
        if self.settings.trading_mode != "live_read_only":
            raise CapabilityError(
                ErrorCode.PERMISSION_DENIED,
                "Live broker reads are disabled while TRADING_MODE is not 'live_read_only'.",
            )
        if not self.settings.live_consent_granted:
            raise CapabilityError(
                ErrorCode.PERMISSION_DENIED,
                "Explicit PIA_LIVE_CONSENT_GRANTED=true is required for live read-only calls.",
            )
        env_var = BROKER_TOKEN_ENV_VARS[broker]
        token = os.getenv(env_var, "").strip()
        if not token:
            raise CapabilityError(
                ErrorCode.INVALID_CREDENTIALS,
                f"Missing credential environment variable '{env_var}' for {broker.value}.",
                details={"broker": broker.value, "env_var": env_var},
            )
        return token

    def safe_get_json(
        self,
        *,
        broker: BrokerName,
        operation: str,
        url: str,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        """Execute a bounded-retry read-only GET after passing all fail-closed guards."""
        self.assert_operation_allowed(operation)
        self.assert_host_allowlisted(url)
        token = self.require_live_credentials(broker)

        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        last_exc: Exception | None = None
        attempts = self.settings.http_max_retries + 1

        with httpx.Client(
            timeout=self.settings.http_timeout_seconds,
            transport=transport,
        ) as client:
            for _ in range(attempts):
                try:
                    resp = client.get(url, headers=headers)
                    if resp.status_code in (401, 403):
                        raise CapabilityError(
                            ErrorCode.INVALID_CREDENTIALS,
                            f"Broker {broker.value} rejected credentials "
                            f"(HTTP {resp.status_code}).",
                        )
                    if resp.status_code >= 500:
                        last_exc = AdapterError(
                            ErrorCode.BROKER_UNAVAILABLE,
                            f"Broker {broker.value} returned HTTP {resp.status_code}.",
                        )
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise AdapterError(
                            ErrorCode.INVALID_INPUT,
                            f"Broker {broker.value} returned non-object JSON payload.",
                        )
                    return data
                except httpx.TimeoutException as exc:
                    last_exc = AdapterError(
                        ErrorCode.BROKER_TIMEOUT,
                        f"Read request to {broker.value} timed out after "
                        f"{self.settings.http_timeout_seconds}s.",
                    )
                    last_exc.__cause__ = exc
                except CapabilityError:
                    raise
                except httpx.HTTPError as exc:
                    last_exc = AdapterError(
                        ErrorCode.BROKER_UNAVAILABLE,
                        f"Broker {broker.value} read failed: {type(exc).__name__}.",
                    )
                    last_exc.__cause__ = exc

        if isinstance(last_exc, AdapterError):
            raise last_exc
        raise AdapterError(
            ErrorCode.BROKER_UNAVAILABLE,
            f"Broker {broker.value} read failed after {attempts} attempt(s).",
        )
