"""Shared fixtures. Everything here is offline and deterministic."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
from hypothesis import settings

from factor_engine.config import EngineConfig, Settings
from factor_engine.services.failure_scenarios import run_failure_scenarios
from factor_engine.services.pipeline import Context, build_context, run_variants
from factor_engine.services.reporting import build_report
from factor_engine.services.simulation import SimulationResult
from factor_engine.services.walkforward import BASELINE

ROOT = Path(__file__).resolve().parents[1]

# Property tests replay the same examples on every run, so CI results do not depend on luck.
settings.register_profile("offline", derandomize=True, deadline=None, max_examples=60)
settings.load_profile("offline")

CONFIG_PATH = ROOT / "config" / "baseline.toml"
FIXTURES_DIR = ROOT / "fixtures" / "synthetic_v1"


@pytest.fixture(scope="session")
def baseline_config() -> EngineConfig:
    return EngineConfig.from_file(CONFIG_PATH)


@pytest.fixture(scope="session")
def context(baseline_config: EngineConfig) -> Context:
    """The committed synthetic dataset, loaded and validated once per test session."""
    settings_ = Settings(config_path=str(CONFIG_PATH), fixtures_dir=str(FIXTURES_DIR))
    return build_context(settings_, baseline_config)


@pytest.fixture(scope="session")
def runs(context: Context) -> Dict[str, SimulationResult]:
    """Baseline, gross-of-costs and every sensitivity variant."""
    return run_variants(context)


@pytest.fixture(scope="session")
def baseline(runs: Dict[str, SimulationResult]) -> SimulationResult:
    return runs[BASELINE]


@pytest.fixture(scope="session")
def report(context: Context, runs: Dict[str, SimulationResult]) -> Dict[str, Any]:
    return build_report(context, runs, run_failure_scenarios(context))
