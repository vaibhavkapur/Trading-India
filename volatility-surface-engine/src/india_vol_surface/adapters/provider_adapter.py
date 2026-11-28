"""Read-only broker/provider adapter boundary with capability enforcement, host allowlist, and retries."""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.parse import urlparse

from india_vol_surface.adapters.base import PROVIDER_CAPABILITY_MATRIX, ProviderCapability
from india_vol_surface.config import EngineSettings, ExecutionMode
from india_vol_surface.domain.contracts import ChainSnapshot
from india_vol_surface.errors import (
    InvalidInputError,
    MissingCapabilityError,
    PermissionDeniedError,
    SourceUnavailableError,
)

# Callable signature for injectable safe-read transport (mocked in offline contract tests)
ReadTransport = Callable[[str, Mapping[str, str], float], Mapping[str, Any]]


class ReadOnlyProviderAdapter:
    """Fail-closed read-only provider adapter separated from core surface logic.

    Enforces:
      - Explicit capability check from PROVIDER_CAPABILITY_MATRIX
      - Strict host allowlist (never silently switches to a production host)
      - Explicit consent & credentials in non-fixture modes
      - Write operations permanently denied at the boundary
      - Timeouts and bounded retries for idempotent read requests only
    """

    def __init__(
        self,
        settings: EngineSettings,
        transport: Optional[ReadTransport] = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    @property
    def capability(self) -> ProviderCapability:
        cap = PROVIDER_CAPABILITY_MATRIX.get(self._settings.provider_name)
        if cap is None:
            raise MissingCapabilityError(
                f"Unknown provider '{self._settings.provider_name}'.",
                details={"provider": self._settings.provider_name},
            )
        return cap

    def validate_host(self, url: str) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise PermissionDeniedError(
                f"Provider endpoint must use HTTPS, got '{parsed.scheme}'.",
                details={"scheme": parsed.scheme},
            )
        host = (parsed.hostname or "").lower()
        if (
            host not in self._settings.provider_allowlist
            or host not in self.capability.allowed_hosts
        ):
            raise PermissionDeniedError(
                f"Host '{host}' is not on the approved allowlist for provider '{self.capability.provider}'.",
                details={"host": host, "provider": self.capability.provider},
            )
        return host

    def place_order(self, *_args: Any, **_kwargs: Any) -> None:
        """Order writes are permanently blocked at the transport boundary."""
        raise PermissionDeniedError(
            "Order placement and write actions are prohibited in the Volatility Surface Engine.",
            details={"provider": self._settings.provider_name, "write_tools_blocked": True},
        )

    def fetch_option_chain(self, endpoint_url: str) -> ChainSnapshot:
        """Execute a bounded-retry read-only fetch against an allowlisted provider endpoint."""
        cap = self.capability
        mode = self._settings.trading_mode

        if mode == ExecutionMode.FIXTURE:
            raise MissingCapabilityError(
                "Remote provider fetch is disabled in TRADING_MODE=fixture. Use FixtureMarketDataAdapter.",
                details={"mode": mode.value, "provider": cap.provider},
            )

        if mode == ExecutionMode.SANDBOX and not cap.supports_sandbox_option_chain:
            raise MissingCapabilityError(
                f"Provider '{cap.provider}' does not expose a documented sandbox option-chain endpoint. "
                "Never silently switching to production.",
                details={"mode": mode.value, "provider": cap.provider},
            )

        if mode == ExecutionMode.LIVE_READ_ONLY:
            if not cap.supports_live_read_only_option_chain:
                raise MissingCapabilityError(
                    f"Provider '{cap.provider}' option-chain read-only adapter is not enabled in MVP.",
                    details={"mode": mode.value, "provider": cap.provider},
                )
            if (
                not self._settings.live_read_only_consent
                or not self._settings.provider_access_token
            ):
                raise PermissionDeniedError(
                    "Live read-only fetch requires explicit consent and a valid access token.",
                    details={"mode": mode.value, "provider": cap.provider},
                )

        self.validate_host(endpoint_url)

        if self._transport is None:
            raise SourceUnavailableError(
                "No HTTP transport configured for read-only provider adapter (offline MVP).",
                details={"provider": cap.provider, "mode": mode.value},
            )

        headers: Dict[str, str] = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._settings.provider_access_token or ''}",
        }

        last_exc: Optional[Exception] = None
        attempts = self._settings.http_max_retries + 1
        for attempt in range(attempts):
            try:
                payload = self._transport(
                    endpoint_url, headers, self._settings.http_timeout_seconds
                )
                try:
                    return ChainSnapshot.model_validate(payload)
                except Exception as exc:
                    raise InvalidInputError(
                        f"Provider '{cap.provider}' returned invalid ChainSnapshot payload: {exc}",
                        details={"provider": cap.provider},
                    ) from exc
            except (InvalidInputError, PermissionDeniedError, MissingCapabilityError):
                raise
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    time.sleep(0.05 * (attempt + 1))

        raise SourceUnavailableError(
            f"Provider '{cap.provider}' failed after {attempts} read attempt(s): {last_exc}",
            details={"provider": cap.provider, "attempts": attempts},
        )
