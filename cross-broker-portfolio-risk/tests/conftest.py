from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from cross_broker_risk.adapters.fixture_provider import FixtureInputProvider
from cross_broker_risk.services.cli import build_engine
from cross_broker_risk.services.config import Settings, load_settings
from cross_broker_risk.services.pipeline import RiskEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = PROJECT_ROOT / "fixtures"


@pytest.fixture(scope="session")
def settings() -> Settings:
    # An empty environment: defaults only, so tests never read a developer's .env.
    return load_settings({})


@pytest.fixture()
def engine(settings: Settings) -> RiskEngine:
    return build_engine(settings)[0]


@pytest.fixture()
def provider(settings: Settings) -> FixtureInputProvider:
    return build_engine(settings)[1]


@pytest.fixture(scope="session")
def baseline_report(settings: Settings) -> dict[str, Any]:
    engine, provider = build_engine(settings)
    return engine.run(provider.load("baseline"))


@pytest.fixture(scope="session")
def degraded_report(settings: Settings) -> dict[str, Any]:
    engine, provider = build_engine(settings)
    return engine.run(provider.load("degraded"))


@pytest.fixture()
def fixture_copy(tmp_path: Path) -> Path:
    """A private, editable copy of the fixture tree."""
    target = tmp_path / "fixtures"
    shutil.copytree(FIXTURE_ROOT, target)
    return target


def expected(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_ROOT / "expected" / f"{name}.json").read_text(encoding="utf-8"))


def provider_for(root: Path, settings: Settings) -> tuple[RiskEngine, FixtureInputProvider]:
    """Engine and provider reading from an alternative fixture root."""
    return build_engine(
        Settings(
            mode=settings.mode,
            fixture_root=root,
            config_path=settings.config_path,
            stress_library_path=settings.stress_library_path,
            api_host=settings.api_host,
            api_port=settings.api_port,
            log_level=settings.log_level,
        )
    )
