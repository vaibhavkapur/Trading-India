"""Explicit placeholder for data sources this project does not implement.

Broker- or vendor-backed providers (the ``paper``, ``sandbox`` and ``live_read_only`` modes of
the repository contract) are planned, not built. This class exists so that asking for one
fails closed with ``MISSING_CAPABILITY`` instead of silently falling back to something else.
It contains no network code and reads no credentials.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict, FrozenSet, List, NoReturn

import polars as pl

from factor_engine.domain.ports import Capability
from factor_engine.errors import EngineError, ErrorCode


class UnsupportedDataProvider:
    def __init__(self, source_name: str) -> None:
        self._source_name = source_name

    def _refuse(self, capability: Capability) -> NoReturn:
        raise EngineError(
            ErrorCode.MISSING_CAPABILITY,
            f"data source '{self._source_name}' is not implemented in this project",
            {"source": self._source_name, "capability": capability.value},
        )

    @property
    def dataset_id(self) -> str:
        return f"unsupported:{self._source_name}"

    def capabilities(self) -> FrozenSet[Capability]:
        return frozenset()

    def instruments(self) -> pl.DataFrame:
        self._refuse(Capability.INSTRUMENTS)

    def sessions(self) -> List[date]:
        self._refuse(Capability.SESSIONS)

    def prices(self) -> pl.DataFrame:
        self._refuse(Capability.DAILY_PRICES)

    def fundamentals_as_of(self, decision_time: datetime, fallback_lag_days: int) -> pl.DataFrame:
        self._refuse(Capability.PIT_FUNDAMENTALS)

    def fundamentals_latest_unsafe(self, period_end_cutoff: date) -> pl.DataFrame:
        self._refuse(Capability.PIT_FUNDAMENTALS)

    def benchmark_levels(self, benchmark_id: str) -> pl.DataFrame:
        self._refuse(Capability.BENCHMARK_LEVELS)

    def describe(self) -> Dict[str, object]:
        return {"dataset_id": self.dataset_id, "implemented": False}
