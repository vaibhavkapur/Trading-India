from __future__ import annotations

import pytest

from equity_backtest.adapters.dataset_io import write_dataset
from equity_backtest.adapters.synthetic import SyntheticSpec, generate_dataset


@pytest.fixture(scope="session")
def synthetic():
    """The default synthetic dataset, generated once."""
    return generate_dataset(SyntheticSpec())


@pytest.fixture(scope="session")
def synthetic_dir(synthetic, tmp_path_factory):
    """The default synthetic dataset on disk, with Parquet bars."""
    return write_dataset(synthetic, tmp_path_factory.mktemp("dataset") / "synthetic")


@pytest.fixture(autouse=True)
def fixture_mode(monkeypatch):
    """Tests never inherit a mode from the developer's shell."""
    monkeypatch.delenv("TRADING_MODE", raising=False)
    monkeypatch.delenv("EBP_RUNS_DIR", raising=False)
    monkeypatch.delenv("EBP_LOG_LEVEL", raising=False)
