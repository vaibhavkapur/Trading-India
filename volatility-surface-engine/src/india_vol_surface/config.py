"""Execution-mode configuration and fail-closed validation."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Mapping, Optional, Tuple

from india_vol_surface.errors import ConfigurationError, PermissionDeniedError

ALLOWED_PROVIDER_HOSTS: Tuple[str, ...] = (
    "api.upstox.com",
    "api-sandbox.upstox.com",
    "api.kite.trade",
    "api.dhan.co",
    "api.groww.in",
)


class ExecutionMode(str, Enum):
    """Supported execution modes per the trading-india shared engineering contract.

    Live order execution is intentionally excluded from this repository.
    """

    FIXTURE = "fixture"
    PAPER = "paper"
    SANDBOX = "sandbox"
    LIVE_READ_ONLY = "live_read_only"


@dataclass(frozen=True)
class EngineSettings:
    """Validated runtime configuration for the Volatility Surface Engine."""

    trading_mode: ExecutionMode = ExecutionMode.FIXTURE
    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = 8023
    fixture_dir: Path = Path("fixtures/v1")
    report_dir: Path = Path("reports")
    max_quote_age_seconds: int = 30
    default_risk_free_rate: Decimal = Decimal("0.0650")
    default_dividend_yield: Decimal = Decimal("0.0120")
    min_slice_quotes: int = 5
    sparse_slice_threshold: int = 7
    bootstrap_samples: int = 64
    random_seed: int = 42
    http_timeout_seconds: float = 5.0
    http_max_retries: int = 2
    provider_name: str = "fixture"
    provider_allowlist: Tuple[str, ...] = field(default_factory=lambda: ALLOWED_PROVIDER_HOSTS)
    provider_api_key: Optional[str] = None
    provider_access_token: Optional[str] = None
    live_read_only_consent: bool = False

    def validate(self) -> None:
        if self.port <= 0 or self.port > 65535:
            raise ConfigurationError(f"Invalid port: {self.port}")
        if self.max_quote_age_seconds <= 0:
            raise ConfigurationError("max_quote_age_seconds must be positive")
        if self.min_slice_quotes < 3:
            raise ConfigurationError("min_slice_quotes must be at least 3")
        if self.sparse_slice_threshold < self.min_slice_quotes:
            raise ConfigurationError("sparse_slice_threshold must be >= min_slice_quotes")
        if self.bootstrap_samples < 8:
            raise ConfigurationError("bootstrap_samples must be at least 8")
        if self.http_timeout_seconds <= 0:
            raise ConfigurationError("http_timeout_seconds must be positive")
        if self.http_max_retries < 0 or self.http_max_retries > 5:
            raise ConfigurationError("http_max_retries must be in [0, 5]")

        # Fail closed when non-fixture remote access is requested without explicit consent/creds
        if self.trading_mode == ExecutionMode.LIVE_READ_ONLY:
            if not self.live_read_only_consent:
                raise PermissionDeniedError(
                    "live_read_only mode requires explicit VSE_LIVE_READ_ONLY_CONSENT=true."
                )
            if not self.provider_api_key or not self.provider_access_token:
                raise PermissionDeniedError(
                    "live_read_only mode requires non-empty provider credentials."
                )
        if (
            self.trading_mode == ExecutionMode.SANDBOX
            and self.provider_name != "fixture"
            and not self.provider_access_token
        ):
            raise PermissionDeniedError(
                "sandbox provider mode requires an explicit sandbox access token."
            )

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> EngineSettings:
        src = os.environ if env is None else env
        raw_mode = src.get("TRADING_MODE", "fixture").strip().lower()
        try:
            mode = ExecutionMode(raw_mode)
        except ValueError as exc:
            valid = ", ".join(m.value for m in ExecutionMode)
            raise ConfigurationError(
                f"Unsupported TRADING_MODE '{raw_mode}'. Allowed modes: {valid}. "
                "Live execution mode is prohibited."
            ) from exc

        allowlist_raw = src.get("VSE_PROVIDER_ALLOWLIST", "")
        allowlist = (
            tuple(h.strip().lower() for h in allowlist_raw.split(",") if h.strip())
            if allowlist_raw.strip()
            else ALLOWED_PROVIDER_HOSTS
        )

        def _parse_int(key: str, default: int) -> int:
            raw = src.get(key)
            if raw is None or not raw.strip():
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise ConfigurationError(f"Invalid integer for {key}: {raw}") from exc

        def _parse_float(key: str, default: float) -> float:
            raw = src.get(key)
            if raw is None or not raw.strip():
                return default
            try:
                return float(raw)
            except ValueError as exc:
                raise ConfigurationError(f"Invalid float for {key}: {raw}") from exc

        def _parse_decimal(key: str, default: str) -> Decimal:
            raw = src.get(key, default)
            try:
                return Decimal(raw)
            except Exception as exc:
                raise ConfigurationError(f"Invalid decimal for {key}: {raw}") from exc

        settings = cls(
            trading_mode=mode,
            log_level=src.get("VSE_LOG_LEVEL", "INFO").strip().upper(),
            host=src.get("VSE_HOST", "127.0.0.1").strip(),
            port=_parse_int("VSE_PORT", 8023),
            fixture_dir=Path(src.get("VSE_FIXTURE_DIR", "fixtures/v1")),
            report_dir=Path(src.get("VSE_REPORT_DIR", "reports")),
            max_quote_age_seconds=_parse_int("VSE_MAX_QUOTE_AGE_SECONDS", 30),
            default_risk_free_rate=_parse_decimal("VSE_DEFAULT_RISK_FREE_RATE", "0.0650"),
            default_dividend_yield=_parse_decimal("VSE_DEFAULT_DIVIDEND_YIELD", "0.0120"),
            min_slice_quotes=_parse_int("VSE_MIN_SLICE_QUOTES", 5),
            sparse_slice_threshold=_parse_int("VSE_SPARSE_SLICE_THRESHOLD", 7),
            bootstrap_samples=_parse_int("VSE_BOOTSTRAP_SAMPLES", 64),
            random_seed=_parse_int("VSE_RANDOM_SEED", 42),
            http_timeout_seconds=_parse_float("VSE_HTTP_TIMEOUT_SECONDS", 5.0),
            http_max_retries=_parse_int("VSE_HTTP_MAX_RETRIES", 2),
            provider_name=src.get("VSE_PROVIDER_NAME", "fixture").strip().lower(),
            provider_allowlist=allowlist,
            provider_api_key=src.get("VSE_PROVIDER_API_KEY") or None,
            provider_access_token=src.get("VSE_PROVIDER_ACCESS_TOKEN") or None,
            live_read_only_consent=src.get("VSE_LIVE_READ_ONLY_CONSENT", "false").strip().lower()
            == "true",
        )
        settings.validate()
        return settings

    def redacted_summary(self) -> Mapping[str, object]:
        """Return safe configuration summary with credentials redacted."""
        return {
            "trading_mode": self.trading_mode.value,
            "host": self.host,
            "port": self.port,
            "fixture_dir": str(self.fixture_dir),
            "report_dir": str(self.report_dir),
            "max_quote_age_seconds": self.max_quote_age_seconds,
            "default_risk_free_rate": str(self.default_risk_free_rate),
            "default_dividend_yield": str(self.default_dividend_yield),
            "min_slice_quotes": self.min_slice_quotes,
            "sparse_slice_threshold": self.sparse_slice_threshold,
            "bootstrap_samples": self.bootstrap_samples,
            "random_seed": self.random_seed,
            "provider_name": self.provider_name,
            "provider_allowlist": list(self.provider_allowlist),
            "provider_api_key": "[REDACTED]" if self.provider_api_key else None,
            "provider_access_token": "[REDACTED]" if self.provider_access_token else None,
            "live_read_only_consent": self.live_read_only_consent,
        }
