"""Integration tests for walk-forward pipeline determinism, DuckDB persistence, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.cli import main as cli_main
from stat_arb.config import ExecutionMode, RunConfig
from stat_arb.services.reporting import export_report_json, persist_run_to_duckdb
from stat_arb.services.robustness import run_walk_forward_pipeline

pytestmark = pytest.mark.integration


def test_walk_forward_rerun_determinism_and_persistence(
    fixture_adapter: DuckDBFixtureAdapter,
    tmp_path: Path,
) -> None:
    cfg = RunConfig(mode=ExecutionMode.FIXTURE, seed=20261128)
    run1 = run_walk_forward_pipeline(fixture_adapter, fixture_adapter, fixture_adapter, cfg)
    run2 = run_walk_forward_pipeline(fixture_adapter, fixture_adapter, fixture_adapter, cfg)

    assert len(run1.report.folds) >= 3
    assert run1.report.aggregate_gross_pnl_inr == run2.report.aggregate_gross_pnl_inr
    assert run1.report.aggregate_total_costs_inr == run2.report.aggregate_total_costs_inr
    assert run1.report.aggregate_net_pnl_inr == run2.report.aggregate_net_pnl_inr
    assert run1.report.total_trades == run2.report.total_trades
    assert run1.report.baselines == run2.report.baselines
    assert run1.report.bootstrap_intervals == run2.report.bootstrap_intervals
    assert len(run1.report.regime_sensitivity) >= 2
    assert len(run1.report.rolling_stability) >= 1

    # Export JSON and persist to DuckDB
    json_path = export_report_json(run1, tmp_path / "report.json")
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == run1.report.schema_version
    assert len(loaded["assumptions"]) >= 5
    assert "RESEARCH SIMULATION ONLY" in loaded["disclaimer"]

    db_path = persist_run_to_duckdb(run1, tmp_path / "runs.duckdb")
    conn = duckdb.connect(str(db_path))
    try:
        run_cnt = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        fold_cnt = conn.execute("SELECT COUNT(*) FROM fold_metrics").fetchone()[0]
        trd_cnt = conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]
    finally:
        conn.close()
    assert run_cnt == 1
    assert fold_cnt == len(run1.report.folds)
    assert trd_cnt == run1.report.total_trades


def test_cli_generate_health_and_report_roundtrip(tmp_path: Path) -> None:
    fdir = tmp_path / "cli_fixtures"
    out_json = tmp_path / "cli_report.json"
    out_db = tmp_path / "cli_runs.duckdb"

    assert cli_main(["generate-fixtures", "--output-dir", str(fdir), "--seed", "20261128"]) == 0
    assert cli_main(["health", "--fixture-dir", str(fdir)]) == 0
    assert (
        cli_main(
            [
                "report",
                "--fixture-dir",
                str(fdir),
                "--output",
                str(out_json),
                "--duckdb-path",
                str(out_db),
            ]
        )
        == 0
    )
    assert out_json.exists()
    assert out_db.exists()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["total_trades"] > 0
