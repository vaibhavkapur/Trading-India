"""One decision date's worth of pipeline inputs: universe, observations and ranking.

Results are cached per decision date and per the configuration sections they depend on, so
sensitivity variants that only change portfolio or cost parameters reuse the same signals.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

import polars as pl

from factor_engine.config import EngineConfig
from factor_engine.domain.contracts import FactorObservationSet, UniverseSnapshot
from factor_engine.domain.ports import DataProvider
from factor_engine.domain.timeutil import decision_time_utc, parse_hhmm
from factor_engine.observability import Metrics
from factor_engine.services.factors import compute_observations
from factor_engine.services.market_data import PriceMatrix
from factor_engine.services.ranking import RankingResult, rank_universe
from factor_engine.services.universe import build_universe


@dataclass(frozen=True)
class Signal:
    signal_date: date
    decision_time: datetime
    universe: UniverseSnapshot
    observations: FactorObservationSet
    market_cap_paise: Dict[str, int]
    ranking: RankingResult


def _digest(*sections: Any) -> str:
    return hashlib.sha256(json.dumps(sections, sort_keys=True).encode("utf-8")).hexdigest()


class SignalEngine:
    def __init__(
        self,
        *,
        provider: DataProvider,
        prices: PriceMatrix,
        instruments: pl.DataFrame,
        config: EngineConfig,
        metrics: Optional[Metrics] = None,
        cache: Optional[Dict[Tuple[str, str, date], Any]] = None,
    ) -> None:
        self._provider = provider
        self._prices = prices
        self._instruments = instruments
        self._config = config
        self._metrics = metrics or Metrics()
        self._cache = cache if cache is not None else {}
        raw = config.to_dict()
        self._base_key = _digest(raw["lags"], raw["universe"], raw["factors"])
        self._rank_key = _digest(self._base_key, raw["ranking"])

    def decision_time(self, signal_date: date) -> datetime:
        return decision_time_utc(signal_date, parse_hhmm(self._config.lags.decision_time_ist))

    def signal(self, signal_date: date) -> Signal:
        cfg = self._config
        decision_time = self.decision_time(signal_date)

        base_key = ("base", self._base_key, signal_date)
        if base_key not in self._cache:
            with self._metrics.timer("stage.universe"):
                universe = build_universe(
                    as_of_date=signal_date,
                    decision_time=decision_time,
                    prices=self._prices,
                    instruments=self._instruments,
                    cfg=cfg.universe,
                    dataset_id=self._provider.dataset_id,
                )
            with self._metrics.timer("stage.pit_fundamentals"):
                fundamentals = self._provider.fundamentals_as_of(
                    decision_time, cfg.lags.fundamentals_fallback_lag_days
                )
            with self._metrics.timer("stage.factors"):
                computation = compute_observations(
                    as_of_date=signal_date,
                    decision_time=decision_time,
                    prices=self._prices,
                    fundamentals=fundamentals,
                    dataset_id=self._provider.dataset_id,
                    lags=cfg.lags,
                    factors=cfg.factors,
                    source=self._provider.dataset_id,
                )
            self._metrics.count("signals.computed")
            self._cache[base_key] = (universe, computation)
        universe, computation = self._cache[base_key]

        rank_key = ("rank", self._rank_key, signal_date)
        if rank_key not in self._cache:
            with self._metrics.timer("stage.ranking"):
                self._cache[rank_key] = rank_universe(
                    computation.observations, universe, cfg.ranking, cfg.factors
                )
        return Signal(
            signal_date=signal_date,
            decision_time=decision_time,
            universe=universe,
            observations=computation.observations,
            market_cap_paise=computation.market_cap_paise,
            ranking=self._cache[rank_key],
        )
