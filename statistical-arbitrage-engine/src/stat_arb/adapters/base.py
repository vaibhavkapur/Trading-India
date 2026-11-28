"""Adapter interfaces, provider configuration, and capability matrix."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlparse

import polars as pl

from stat_arb.domain.contracts import (
    BarRecord,
    BorrowAvailabilityRecord,
    InstrumentRecord,
)
from stat_arb.errors import ErrorCode, StatArbError, require


@dataclass(frozen=True)
class CapabilityMatrix:
    """Explicit dated capability declaration for a data/broker provider."""

    provider_name: str
    effective_date: str
    supports_cash_equities: bool
    supports_historical_eod: bool
    supports_slbm_borrow: bool
    supports_sandbox_orders: bool
    supports_live_execution: bool = False  # Intentionally False across this repo
    max_requests_per_second: float = 3.0
    notes: str = ""


@dataclass(frozen=True)
class ProviderConfig:
    """Validated transport settings for optional credentialed adapters."""

    provider_name: str
    base_url: str
    allowed_hosts: Tuple[str, ...]
    timeout_seconds: float = 5.0
    max_retries: int = 2
    api_key: Optional[str] = None
    access_token: Optional[str] = None
    explicit_consent: bool = False

    def validate(self) -> None:
        require(
            self.timeout_seconds > 0 and self.timeout_seconds <= 30.0,
            ErrorCode.CONFIG_INVALID,
            "timeout_seconds must be in (0, 30]",
            timeout_seconds=self.timeout_seconds,
        )
        require(
            0 <= self.max_retries <= 3,
            ErrorCode.CONFIG_INVALID,
            "max_retries must be in [0, 3] for bounded safe reads",
            max_retries=self.max_retries,
        )
        parsed = urlparse(self.base_url)
        require(
            parsed.scheme == "https" and bool(parsed.hostname),
            ErrorCode.CONFIG_INVALID,
            "base_url must be a valid https URL",
            provider=self.provider_name,
        )
        if parsed.hostname not in self.allowed_hosts:
            raise StatArbError(
                ErrorCode.PERMISSION_DENIED,
                f"Host '{parsed.hostname}' is not in the provider allowlist",
                provider=self.provider_name,
                host=parsed.hostname,
            )


class InstrumentMasterAdapter(Protocol):
    def get_instruments(self, as_of_date: date) -> List[InstrumentRecord]: ...


class MarketDataAdapter(Protocol):
    def get_bars(
        self,
        instrument_ids: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> List[BarRecord]: ...

    def get_bars_frame(
        self,
        instrument_ids: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame: ...

    def get_trading_dates(self) -> List[date]: ...


class BorrowAdapter(Protocol):
    def get_borrow_availability(
        self,
        instrument_ids: Sequence[str],
        as_of_date: date,
    ) -> Dict[str, Optional[BorrowAvailabilityRecord]]: ...

    def get_source_metadata(self) -> Dict[str, Any]: ...
