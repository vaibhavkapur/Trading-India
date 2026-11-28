"""Adapter protocols and dated provider capability matrix."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Dict, List, Mapping, Optional, Protocol

from india_vol_surface.domain.contracts import ChainSnapshot, InstrumentContract


@dataclass(frozen=True)
class ProviderCapability:
    """Explicit, dated provider capability entry (never inferred from having a brokerage account)."""

    provider: str
    as_of_date: str
    supports_fixture_mode: bool
    supports_sandbox_option_chain: bool
    supports_live_read_only_option_chain: bool
    supports_instrument_master_read: bool
    write_tools_blocked: bool
    verified_against_live_broker: bool
    allowed_hosts: List[str]
    notes: str

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


PROVIDER_CAPABILITY_MATRIX: Dict[str, ProviderCapability] = {
    "fixture": ProviderCapability(
        provider="fixture",
        as_of_date="2026-11-28",
        supports_fixture_mode=True,
        supports_sandbox_option_chain=False,
        supports_live_read_only_option_chain=False,
        supports_instrument_master_read=True,
        write_tools_blocked=True,
        verified_against_live_broker=False,
        allowed_hosts=[],
        notes="Deterministic offline synthetic NSE:NIFTY fixtures; default mode for CI and demos.",
    ),
    "upstox": ProviderCapability(
        provider="upstox",
        as_of_date="2026-11-28",
        supports_fixture_mode=False,
        supports_sandbox_option_chain=False,
        supports_live_read_only_option_chain=True,
        supports_instrument_master_read=True,
        write_tools_blocked=True,
        verified_against_live_broker=False,
        allowed_hosts=["api.upstox.com", "api-sandbox.upstox.com"],
        notes=(
            "Upstox sandbox covers order placement endpoints, not option-chain market data. "
            "Live read-only requires explicit consent, valid token, and account API entitlement "
            "(unverified offline)."
        ),
    ),
    "zerodha": ProviderCapability(
        provider="zerodha",
        as_of_date="2026-11-28",
        supports_fixture_mode=False,
        supports_sandbox_option_chain=False,
        supports_live_read_only_option_chain=True,
        supports_instrument_master_read=True,
        write_tools_blocked=True,
        verified_against_live_broker=False,
        allowed_hosts=["api.kite.trade"],
        notes=(
            "Requires Kite Connect paid API subscription and explicit read-only consent; "
            "no public sandbox assumed (unverified offline)."
        ),
    ),
    "dhan": ProviderCapability(
        provider="dhan",
        as_of_date="2026-11-28",
        supports_fixture_mode=False,
        supports_sandbox_option_chain=False,
        supports_live_read_only_option_chain=True,
        supports_instrument_master_read=True,
        write_tools_blocked=True,
        verified_against_live_broker=False,
        allowed_hosts=["api.dhan.co"],
        notes=(
            "Requires DhanHQ Data API subscription; MCP write tools explicitly denied at boundary "
            "(unverified offline)."
        ),
    ),
    "groww": ProviderCapability(
        provider="groww",
        as_of_date="2026-11-28",
        supports_fixture_mode=False,
        supports_sandbox_option_chain=False,
        supports_live_read_only_option_chain=False,
        supports_instrument_master_read=False,
        write_tools_blocked=True,
        verified_against_live_broker=False,
        allowed_hosts=["api.groww.in"],
        notes=(
            "Option-chain read-only surface adapter not enabled in MVP; Groww write tools "
            "explicitly denied at boundary (unverified offline)."
        ),
    ),
}


class InstrumentMasterAdapter(Protocol):
    """Port for loading effective-dated NSE/BSE option contracts."""

    def load_instruments(
        self,
        *,
        underlying: str = "NSE:NIFTY",
        effective_date: Optional[date] = None,
    ) -> Mapping[str, InstrumentContract]: ...


class MarketDataAdapter(Protocol):
    """Port for fetching an option chain snapshot."""

    def load_chain_snapshot(
        self,
        *,
        scenario: str = "clean",
        underlying: str = "NSE:NIFTY",
    ) -> ChainSnapshot: ...
