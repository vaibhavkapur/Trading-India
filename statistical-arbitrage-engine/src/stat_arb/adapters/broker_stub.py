"""Read-only / sandbox broker adapter boundary stub (separated from core logic).

Enforces:
- Dated capability matrix per Indian broker (unverified until live entitlement confirmed).
- Strict host allowlist and bounded timeout/retry validation.
- Fail-closed behavior on missing credentials, unclear permissions, or any write/order call.
- Redacted structured logging (never logs raw tokens or account IDs).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional

from stat_arb.adapters.base import CapabilityMatrix, ProviderConfig
from stat_arb.errors import ErrorCode, StatArbError
from stat_arb.observability import StructuredLogger

BROKER_CAPABILITY_MATRIX: Dict[str, CapabilityMatrix] = {
    "zerodha": CapabilityMatrix(
        provider_name="zerodha",
        effective_date="2026-11-28",
        supports_cash_equities=True,
        supports_historical_eod=True,
        supports_slbm_borrow=False,
        supports_sandbox_orders=False,
        supports_live_execution=False,
        max_requests_per_second=3.0,
        notes="Requires separate Kite Connect historical data entitlement; no documented order sandbox assumed.",
    ),
    "upstox": CapabilityMatrix(
        provider_name="upstox",
        effective_date="2026-11-28",
        supports_cash_equities=True,
        supports_historical_eod=True,
        supports_slbm_borrow=False,
        supports_sandbox_orders=True,
        supports_live_execution=False,
        max_requests_per_second=5.0,
        notes="Documented Upstox sandbox exists for order testing; SLBM short borrow feed not assumed.",
    ),
    "groww": CapabilityMatrix(
        provider_name="groww",
        effective_date="2026-11-28",
        supports_cash_equities=True,
        supports_historical_eod=False,
        supports_slbm_borrow=False,
        supports_sandbox_orders=False,
        supports_live_execution=False,
        max_requests_per_second=3.0,
        notes="Write tools denied at transport boundary; historical/SLBM capability unverified.",
    ),
    "dhan": CapabilityMatrix(
        provider_name="dhan",
        effective_date="2026-11-28",
        supports_cash_equities=True,
        supports_historical_eod=True,
        supports_slbm_borrow=False,
        supports_sandbox_orders=False,
        supports_live_execution=False,
        max_requests_per_second=5.0,
        notes="Data API subscription required; write tools denied at transport boundary.",
    ),
}

ALLOWED_HOSTS_BY_PROVIDER: Dict[str, tuple[str, ...]] = {
    "zerodha": ("api.kite.trade",),
    "upstox": ("api.upstox.com", "api-sandbox.upstox.com"),
    "groww": ("api.groww.in",),
    "dhan": ("api.dhan.co",),
}


class ReadOnlyBrokerStub:
    """Offline-safe boundary stub for optional broker/data integrations."""

    def __init__(
        self,
        config: ProviderConfig,
        logger: Optional[StructuredLogger] = None,
    ) -> None:
        self.logger = logger or StructuredLogger("stat_arb.broker_stub")
        config.validate()
        if config.provider_name not in BROKER_CAPABILITY_MATRIX:
            raise StatArbError(
                ErrorCode.MISSING_CAPABILITY,
                f"Unknown broker provider '{config.provider_name}'",
                provider=config.provider_name,
            )
        self.config = config
        self.capabilities = BROKER_CAPABILITY_MATRIX[config.provider_name]
        self.logger.info(
            "broker_stub_initialized",
            provider=config.provider_name,
            base_url=config.base_url,
            api_key=config.api_key,
            access_token=config.access_token,
            explicit_consent=config.explicit_consent,
        )

    def _require_credentials_and_consent(self) -> None:
        if not self.config.explicit_consent:
            raise StatArbError(
                ErrorCode.PERMISSION_DENIED,
                "Explicit user consent is required before accessing a broker adapter",
                provider=self.config.provider_name,
            )
        if not self.config.api_key or not self.config.access_token:
            raise StatArbError(
                ErrorCode.PERMISSION_DENIED,
                "Missing API credentials; failing closed",
                provider=self.config.provider_name,
            )

    def fetch_historical_bars(self, symbol: str, start: date, end: date) -> Dict[str, Any]:
        """Explicitly fail closed or report unsupported capability in offline MVP."""
        self._require_credentials_and_consent()
        if not self.capabilities.supports_historical_eod:
            raise StatArbError(
                ErrorCode.MISSING_CAPABILITY,
                f"Provider '{self.config.provider_name}' does not support historical EOD in capability matrix",
                provider=self.config.provider_name,
                capability="historical_eod",
            )
        raise StatArbError(
            ErrorCode.MISSING_CAPABILITY,
            "Live network historical fetch is disabled in offline MVP; use fixture mode",
            provider=self.config.provider_name,
            symbol=symbol,
            start=start.isoformat(),
            end=end.isoformat(),
        )

    def fetch_slbm_borrow(self, symbol: str, as_of: date) -> Dict[str, Any]:
        self._require_credentials_and_consent()
        raise StatArbError(
            ErrorCode.MISSING_CAPABILITY,
            f"Provider '{self.config.provider_name}' does not expose verified SLBM short-borrow feeds",
            provider=self.config.provider_name,
            symbol=symbol,
            as_of=as_of.isoformat(),
        )

    def place_order(self, order_payload: Dict[str, Any]) -> None:
        """Unconditionally block live/write order calls at the transport boundary."""
        self.logger.warning(
            "unsafe_order_write_blocked",
            provider=self.config.provider_name,
            order_keys=sorted(order_payload.keys()),
        )
        raise StatArbError(
            ErrorCode.UNSAFE_WRITE_BLOCKED,
            "Order placement is unconditionally disabled in statistical-arbitrage-engine",
            provider=self.config.provider_name,
        )
