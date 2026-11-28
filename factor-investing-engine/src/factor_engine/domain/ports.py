"""Ports the core depends on. Adapters implement these; the core never imports an adapter."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Dict, FrozenSet, Iterable, List, Protocol

import polars as pl

from factor_engine.errors import EngineError, ErrorCode


class Capability(str, Enum):
    INSTRUMENTS = "instruments"
    SESSIONS = "sessions"
    DAILY_PRICES = "daily_prices"
    PIT_FUNDAMENTALS = "pit_fundamentals"
    BENCHMARK_LEVELS = "benchmark_levels"


class DataProvider(Protocol):
    """Read-only source of research inputs. Frames follow ``domain.schemas``."""

    @property
    def dataset_id(self) -> str: ...

    def capabilities(self) -> FrozenSet[Capability]: ...

    def instruments(self) -> pl.DataFrame: ...

    def sessions(self) -> List[date]: ...

    def prices(self) -> pl.DataFrame: ...

    def fundamentals_as_of(self, decision_time: datetime, fallback_lag_days: int) -> pl.DataFrame:
        """Latest revision of each fiscal period that was public at ``decision_time``."""
        ...

    def fundamentals_latest_unsafe(self, period_end_cutoff: date) -> pl.DataFrame:
        """Final revisions regardless of release time. Look-ahead biased: diagnostics only."""
        ...

    def benchmark_levels(self, benchmark_id: str) -> pl.DataFrame: ...

    def describe(self) -> Dict[str, object]: ...


def require_capabilities(provider: DataProvider, needed: Iterable[Capability]) -> None:
    """Fail closed when a provider cannot serve something the pipeline needs."""
    available = provider.capabilities()
    missing = sorted(c.value for c in needed if c not in available)
    if missing:
        raise EngineError(
            ErrorCode.MISSING_CAPABILITY,
            "data provider does not support required capabilities",
            {"missing": missing, "available": sorted(c.value for c in available)},
        )
