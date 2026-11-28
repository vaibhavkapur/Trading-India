"""Adapters for offline fixtures and strictly bounded read-only/sandbox stubs."""

from __future__ import annotations

from stat_arb.adapters.base import (
    BorrowAdapter,
    CapabilityMatrix,
    InstrumentMasterAdapter,
    MarketDataAdapter,
    ProviderConfig,
)
from stat_arb.adapters.broker_stub import ReadOnlyBrokerStub
from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures

__all__ = [
    "BorrowAdapter",
    "CapabilityMatrix",
    "DuckDBFixtureAdapter",
    "InstrumentMasterAdapter",
    "MarketDataAdapter",
    "ProviderConfig",
    "ReadOnlyBrokerStub",
    "generate_synthetic_fixtures",
]
