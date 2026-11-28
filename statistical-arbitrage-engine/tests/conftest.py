"""Shared pytest fixtures for offline deterministic tests."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures


@pytest.fixture(scope="session")
def synthetic_fixture_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out_dir = tmp_path_factory.mktemp("synthetic_v1")
    generate_synthetic_fixtures(out_dir, seed=20261128, num_trading_days=420)
    return out_dir


@pytest.fixture()
def fixture_adapter(synthetic_fixture_dir: Path) -> Iterator[DuckDBFixtureAdapter]:
    adapter = DuckDBFixtureAdapter(synthetic_fixture_dir)
    try:
        yield adapter
    finally:
        adapter.close()
