"""Configuration loading and fail-closed safety validation."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from portfolio_intel.errors import CapabilityError, ErrorCode, ValidationError

ALLOWED_MODES = frozenset({"fixture", "live_read_only"})
FORBIDDEN_MODES = frozenset({"live", "live_execution", "production", "trade"})
DEFAULT_ALLOWED_HOSTS = (
    "api.kite.trade",
    "api.upstox.com",
    "api.groww.in",
    "api.dhan.co",
)


@dataclass(frozen=True)
class Settings:
    trading_mode: str = "fixture"
    fixture_dir: Path = field(default_factory=lambda: Path("fixtures"))
    default_scenario: str = "baseline"
    quote_stale_seconds: int = 900
    snapshot_stale_seconds: int = 3600
    explanation_provider: str = "deterministic"
    display_timezone: str = "Asia/Kolkata"
    live_consent_granted: bool = False
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    http_timeout_seconds: float = 5.0
    http_max_retries: int = 2
    concentration_single_stock_warn_pct: float = 25.0
    concentration_sector_warn_pct: float = 40.0

    def validate(self) -> None:
        mode = self.trading_mode.strip().lower()
        if mode in FORBIDDEN_MODES:
            raise CapabilityError(
                ErrorCode.WRITE_OPERATION_DENIED,
                f"Execution mode '{mode}' is prohibited; this agent is strictly read-only.",
            )
        if mode not in ALLOWED_MODES:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                f"Unsupported TRADING_MODE '{self.trading_mode}'. "
                f"Supported: {sorted(ALLOWED_MODES)}.",
            )
        if self.quote_stale_seconds <= 0 or self.snapshot_stale_seconds <= 0:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                "Staleness thresholds must be positive integers.",
            )
        if self.http_timeout_seconds <= 0 or self.http_max_retries < 0:
            raise ValidationError(
                ErrorCode.INVALID_INPUT,
                "HTTP timeout must be positive and max retries non-negative.",
            )
        if mode == "live_read_only" and not self.live_consent_granted:
            raise CapabilityError(
                ErrorCode.PERMISSION_DENIED,
                "live_read_only mode requires explicit PIA_LIVE_CONSENT_GRANTED=true.",
            )

    @classmethod
    def from_env(cls, base_dir: Path | None = None) -> Settings:
        root = base_dir or Path.cwd()
        raw_fixture = os.getenv("PIA_FIXTURE_DIR", "fixtures")
        fixture_path = Path(raw_fixture)
        if not fixture_path.is_absolute():
            fixture_path = root / fixture_path

        hosts_raw = os.getenv("PIA_ALLOWED_HOSTS", ",".join(DEFAULT_ALLOWED_HOSTS))
        allowed_hosts = tuple(h.strip().lower() for h in hosts_raw.split(",") if h.strip())

        settings = cls(
            trading_mode=os.getenv("TRADING_MODE", "fixture").strip().lower(),
            fixture_dir=fixture_path,
            default_scenario=os.getenv("PIA_DEFAULT_SCENARIO", "baseline").strip(),
            quote_stale_seconds=int(os.getenv("PIA_QUOTE_STALE_SECONDS", "900")),
            snapshot_stale_seconds=int(os.getenv("PIA_SNAPSHOT_STALE_SECONDS", "3600")),
            explanation_provider=os.getenv("PIA_EXPLANATION_PROVIDER", "deterministic").strip(),
            display_timezone=os.getenv("PIA_DISPLAY_TIMEZONE", "Asia/Kolkata").strip(),
            live_consent_granted=os.getenv("PIA_LIVE_CONSENT_GRANTED", "false").lower() == "true",
            allowed_hosts=allowed_hosts,
            http_timeout_seconds=float(os.getenv("PIA_HTTP_TIMEOUT_SECONDS", "5.0")),
            http_max_retries=int(os.getenv("PIA_HTTP_MAX_RETRIES", "2")),
        )
        settings.validate()
        return settings
