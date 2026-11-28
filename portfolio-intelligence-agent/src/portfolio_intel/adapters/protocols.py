"""Adapter protocols separating core business logic from I/O and broker transport."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from portfolio_intel.domain.models import (
    AccountSnapshot,
    InstrumentRecord,
    QuoteRecord,
    RiskSignal,
)


@dataclass(frozen=True)
class ScenarioBundle:
    scenario: str
    reference_now: datetime
    snapshots: tuple[AccountSnapshot, ...]
    instruments: tuple[InstrumentRecord, ...]
    quotes: tuple[QuoteRecord, ...]
    external_risk_signals: tuple[RiskSignal, ...] = ()


class PortfolioDataAdapter(Protocol):
    """Provides normalized snapshots, instruments, quotes, and optional risk signals."""

    def list_scenarios(self) -> tuple[str, ...]: ...

    def load_scenario(self, scenario: str) -> ScenarioBundle: ...
