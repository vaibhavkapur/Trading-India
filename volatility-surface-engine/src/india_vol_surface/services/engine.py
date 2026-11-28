"""Orchestration service with bounded in-memory surface store, observability, and correlation IDs."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from india_vol_surface.adapters.base import PROVIDER_CAPABILITY_MATRIX
from india_vol_surface.adapters.fixture_adapter import (
    FixtureInstrumentMasterAdapter,
    FixtureMarketDataAdapter,
)
from india_vol_surface.config import EngineSettings
from india_vol_surface.domain.contracts import (
    ChainSnapshot,
    InstrumentContract,
    SmileModel,
    SurfaceBuildResult,
    SurfaceQueryResponse,
)
from india_vol_surface.domain.conventions import EligibilityConfig
from india_vol_surface.domain.diagnostics import DiagnosticsSettings
from india_vol_surface.domain.iv_solver import IVSolverSettings
from india_vol_surface.domain.smile_fit import SmileFitSettings
from india_vol_surface.domain.surface import (
    SurfacePipelineConfig,
    VolatilitySurfaceModel,
    build_surface,
)
from india_vol_surface.errors import SurfaceEngineError, SurfaceNotFoundError
from india_vol_surface.observability import MetricsRegistry, StructuredLogger, new_correlation_id
from india_vol_surface.services.bundle import export_reproduction_bundle
from india_vol_surface.services.plotting import build_plot_payload


class SurfaceEngineService:
    """Thread-safe service managing surface construction, queries, plots, and observability."""

    def __init__(
        self,
        settings: Optional[EngineSettings] = None,
        *,
        max_cached_surfaces: int = 64,
    ) -> None:
        self.settings = settings or EngineSettings()
        self.settings.validate()
        self.logger = StructuredLogger(level=self.settings.log_level)
        self.metrics = MetricsRegistry()
        self._instrument_adapter = FixtureInstrumentMasterAdapter(self.settings.fixture_dir)
        self._market_adapter = FixtureMarketDataAdapter(self.settings.fixture_dir)
        self._max_cached = max(1, max_cached_surfaces)
        self._lock = threading.Lock()
        self._store: OrderedDict[str, SurfaceBuildResult] = OrderedDict()

    def _default_pipeline_config(
        self,
        *,
        preferred_model: SmileModel = SmileModel.SVI,
        reject_on_arbitrage: bool = False,
        enforce_freshness: bool = True,
        require_tick_alignment: bool = True,
    ) -> SurfacePipelineConfig:
        return SurfacePipelineConfig(
            eligibility=EligibilityConfig(
                max_quote_age_seconds=self.settings.max_quote_age_seconds,
                enforce_freshness=enforce_freshness,
                require_tick_alignment=require_tick_alignment,
            ),
            iv_solver=IVSolverSettings(),
            smile_fit=SmileFitSettings(
                preferred_model=preferred_model,
                min_svi_quotes=self.settings.min_slice_quotes,
                seed=self.settings.random_seed,
            ),
            diagnostics=DiagnosticsSettings(
                sparse_min_quotes=self.settings.sparse_slice_threshold,
                bootstrap_samples=self.settings.bootstrap_samples,
                seed=self.settings.random_seed,
            ),
            reject_on_arbitrage=reject_on_arbitrage,
        )

    def _store_surface(self, result: SurfaceBuildResult) -> None:
        with self._lock:
            self._store[result.surface_id] = result
            self._store.move_to_end(result.surface_id)
            while len(self._store) > self._max_cached:
                self._store.popitem(last=False)

    def get_surface(self, surface_id: str) -> SurfaceBuildResult:
        with self._lock:
            result = self._store.get(surface_id)
        if result is None:
            raise SurfaceNotFoundError(
                f"Surface '{surface_id}' not found in engine store.",
                details={"surface_id": surface_id},
            )
        return result

    def build_from_snapshot(
        self,
        snapshot: ChainSnapshot,
        *,
        instruments: Optional[Mapping[str, InstrumentContract]] = None,
        preferred_model: SmileModel = SmileModel.SVI,
        reject_on_arbitrage: bool = False,
        enforce_freshness: bool = True,
        require_tick_alignment: bool = True,
        correlation_id: Optional[str] = None,
    ) -> SurfaceBuildResult:
        cid = correlation_id or new_correlation_id()
        start = time.perf_counter()
        cfg = self._default_pipeline_config(
            preferred_model=preferred_model,
            reject_on_arbitrage=reject_on_arbitrage,
            enforce_freshness=enforce_freshness,
            require_tick_alignment=require_tick_alignment,
        )
        try:
            result = build_surface(
                snapshot=snapshot,
                instruments=instruments,
                config=cfg,
                correlation_id=cid,
            )
            self._store_surface(result)
            duration_ms = (time.perf_counter() - start) * 1000.0
            freshness = max(
                ((snapshot.as_of - q.observation_time).total_seconds() for q in snapshot.quotes),
                default=0.0,
            )
            coverage = result.accepted_quotes / max(result.total_input_quotes, 1)
            self.metrics.record_request(
                duration_ms=duration_ms,
                success=True,
                source_freshness_seconds=freshness,
                quote_coverage_ratio=coverage,
            )
            if result.has_arbitrage_violations:
                viols = sum(1 for d in result.arbitrage_diagnostics if d.severity == "violation")
                self.metrics.record_correctness_flag("arbitrage_violation", viols)
            if result.has_sparse_expiries:
                sparse_n = sum(1 for sd in result.sparse_diagnostics if sd.is_sparse)
                self.metrics.record_correctness_flag("sparse_expiry", sparse_n)
            if result.rejected_quotes > 0:
                self.metrics.record_correctness_flag("rejected_quotes", result.rejected_quotes)

            self.logger.emit(
                "INFO",
                "surface_built",
                correlation_id=cid,
                surface_id=result.surface_id,
                snapshot_id=result.snapshot_id,
                underlying=result.underlying,
                accepted_quotes=result.accepted_quotes,
                rejected_quotes=result.rejected_quotes,
                is_arbitrage_free=result.is_arbitrage_free,
                has_sparse_expiries=result.has_sparse_expiries,
                duration_ms=round(duration_ms, 3),
            )
            return result
        except SurfaceEngineError as exc:
            duration_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record_request(
                duration_ms=duration_ms,
                success=False,
                error_code=exc.code.value,
            )
            self.logger.emit(
                "WARNING",
                "surface_build_failed",
                correlation_id=cid,
                error_code=exc.code.value,
                message=exc.message,
                duration_ms=round(duration_ms, 3),
            )
            raise

    def build_from_fixture(
        self,
        scenario: str = "clean",
        *,
        underlying: str = "NSE:NIFTY",
        preferred_model: SmileModel = SmileModel.SVI,
        reject_on_arbitrage: bool = False,
        correlation_id: Optional[str] = None,
    ) -> SurfaceBuildResult:
        snapshot = self._market_adapter.load_chain_snapshot(
            scenario=scenario,
            underlying=underlying,
        )
        instruments = self._instrument_adapter.load_instruments(
            underlying=underlying,
            effective_date=snapshot.effective_date,
        )
        return self.build_from_snapshot(
            snapshot=snapshot,
            instruments=instruments,
            preferred_model=preferred_model,
            reject_on_arbitrage=reject_on_arbitrage,
            correlation_id=correlation_id,
        )

    def query_surface(
        self,
        surface_id: str,
        *,
        expiry_years: Optional[float] = None,
        expiry_date: Optional[date] = None,
        strike: Optional[Decimal] = None,
        log_moneyness: Optional[float] = None,
        allow_extrapolation: bool = False,
    ) -> SurfaceQueryResponse:
        result = self.get_surface(surface_id)
        model = VolatilitySurfaceModel(result)
        return model.query(
            expiry_years=expiry_years,
            expiry_date=expiry_date,
            strike=strike,
            log_moneyness=log_moneyness,
            allow_extrapolation=allow_extrapolation,
        )

    def get_plots(self, surface_id: str) -> Dict[str, Any]:
        result = self.get_surface(surface_id)
        return build_plot_payload(result)

    def export_bundle(
        self,
        surface_id: str,
        output_dir: Path,
        *,
        prefix: str = "surface",
    ) -> Dict[str, Any]:
        result = self.get_surface(surface_id)
        return export_reproduction_bundle(result, output_dir=output_dir, prefix=prefix)

    def health(self) -> Dict[str, Any]:
        with self._lock:
            cached = len(self._store)
        return {
            "status": "ok",
            "service": "indian-volatility-surface-engine",
            "mode": self.settings.trading_mode.value,
            "cached_surfaces": cached,
            "max_cached_surfaces": self._max_cached,
            "config": dict(self.settings.redacted_summary()),
        }

    def capabilities(self) -> Dict[str, Any]:
        return {
            "mode": self.settings.trading_mode.value,
            "providers": {name: cap.to_dict() for name, cap in PROVIDER_CAPABILITY_MATRIX.items()},
            "scenarios": self._market_adapter.list_scenarios(),
        }
