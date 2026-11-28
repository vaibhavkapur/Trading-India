"""Required scenario: the same seed and configuration reproduce the same results.

Identity is checked at three levels: in memory, on disk, and across separate Python
processes with different hash seeds.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from equity_backtest.adapters import run_store
from equity_backtest.adapters.dataset_io import write_dataset
from equity_backtest.adapters.synthetic import SyntheticSpec, generate_dataset
from equity_backtest.app import execute_run, verify_run
from equity_backtest.domain.rng import derive_rng
from equity_backtest.services.config import BacktestConfig, ExecutionSettings
from equity_backtest.services.simulator import run_backtest
from equity_backtest.strategies import build_strategy
from helpers import P

PROJECT = Path(__file__).resolve().parents[2]


def _config(**changes) -> BacktestConfig:
    base = BacktestConfig(
        start_date=date(2023, 1, 2),
        end_date=date(2024, 12, 31),
        initial_cash_e4=P(20_000_000),
        strategy_name="momentum_rotation",
        strategy_params={"lookback": 20, "top_n": 3, "rebalance_every": 5},
        seed=11,
        execution=ExecutionSettings(
            slippage_bps="5",
            slippage_jitter_bps="3",
            max_participation_rate="0.02",
            order_ttl_sessions=2,
        ),
    )
    return replace(base, **changes)


def _run(data, cfg):
    return run_backtest(data, build_strategy(cfg.strategy_name, cfg.strategy_params), cfg)


def test_two_runs_of_the_same_inputs_are_identical_in_every_table(synthetic):
    first, second = _run(synthetic, _config()), _run(synthetic, _config())

    assert len(first.fills) > 100
    assert first.run_id == second.run_id
    assert first.result_hash == second.result_hash
    assert first.tables() == second.tables()
    assert first.metrics == second.metrics
    assert first.benchmark == second.benchmark
    assert first.manifest == second.manifest


def test_generating_the_dataset_again_gives_the_same_content_hash(synthetic):
    again = generate_dataset(SyntheticSpec())

    assert again.content_hash == synthetic.content_hash
    assert again.bars == synthetic.bars
    assert generate_dataset(SyntheticSpec(seed=8)).content_hash != synthetic.content_hash


def test_a_different_seed_changes_the_run_and_only_because_of_the_seeded_jitter(synthetic):
    base, other = _run(synthetic, _config(seed=11)), _run(synthetic, _config(seed=12))

    assert base.run_id != other.run_id
    assert base.result_hash != other.result_hash
    assert base.manifest["seed"] == 11 and other.manifest["seed"] == 12

    # With no jitter nothing in the run draws a random number, so the seed changes the
    # run's identity but not its results.
    quiet = ExecutionSettings(slippage_bps="5", max_participation_rate="0.02")
    first = _run(synthetic, _config(seed=11, execution=quiet))
    second = _run(synthetic, _config(seed=12, execution=quiet))
    assert first.result_hash == second.result_hash
    assert first.run_id != second.run_id


@pytest.mark.parametrize(
    "change",
    [
        {"initial_cash_e4": P(20_000_001)},
        {"strategy_params": {"lookback": 21, "top_n": 3, "rebalance_every": 5}},
        {"execution": ExecutionSettings(slippage_bps="6")},
        {"cost_model": "zero"},
        {"delisting_unknown_value": "write_off"},
        {"decision_delay_minutes": 20},
        {"end_date": date(2024, 12, 30)},
    ],
    ids=lambda change: next(iter(change)),
)
def test_any_change_to_the_configuration_changes_the_runs_identity(synthetic, change):
    base, changed = _run(synthetic, _config()), _run(synthetic, _config(**change))

    assert base.manifest["config_hash"] != changed.manifest["config_hash"]
    assert base.run_id != changed.run_id


def test_equivalent_spellings_of_a_setting_are_the_same_configuration(synthetic):
    plain = _config(execution=ExecutionSettings(slippage_bps="5"))
    padded = _config(execution=ExecutionSettings(slippage_bps="5.00"))

    assert _run(synthetic, plain).run_id == _run(synthetic, padded).run_id


def test_different_data_gives_a_different_run_id_for_the_same_configuration(synthetic):
    other = generate_dataset(SyntheticSpec(seed=8))

    first, second = _run(synthetic, _config()), _run(other, _config())
    assert first.manifest["config_hash"] == second.manifest["config_hash"]
    assert first.run_id != second.run_id


def test_no_wall_clock_time_is_part_of_the_manifest_or_any_table(synthetic):
    result = _run(synthetic, _config())
    today = date.today().isoformat()

    assert today not in json.dumps(result.manifest)
    assert today not in json.dumps(result.tables())
    assert "loop_seconds" in result.runtime  # timings live here, outside every hash


def test_seeded_streams_are_independent_and_repeatable():
    first = [derive_rng(5, "execution.slippage").randrange(1000) for _ in range(3)]
    again = [derive_rng(5, "execution.slippage").randrange(1000) for _ in range(3)]
    other_stream = [derive_rng(5, "strategy").randrange(1000) for _ in range(3)]
    other_seed = [derive_rng(6, "execution.slippage").randrange(1000) for _ in range(3)]

    assert first == again
    assert first != other_stream
    assert first != other_seed


def test_a_stored_run_is_rewritten_byte_for_byte_and_verifies(synthetic, synthetic_dir, tmp_path):
    out = tmp_path / "runs"
    result, run_dir = execute_run(synthetic, _config(), out, dataset_path=str(synthetic_dir))
    deterministic = ["manifest.json", "metrics.json", "report.json", "report.md"]
    before = {name: (run_dir / name).read_bytes() for name in deterministic}
    tables_before = run_store.read_tables(run_dir)

    again, run_dir_again = execute_run(synthetic, _config(), out, dataset_path=str(synthetic_dir))

    assert run_dir_again == run_dir  # the same inputs land in the same directory
    assert {name: (run_dir / name).read_bytes() for name in deterministic} == before
    assert run_store.read_tables(run_dir) == tables_before == result.tables()
    assert [path.name for path in out.iterdir()] == [result.run_id]

    report = verify_run(run_dir)
    assert report["verified"] is True
    assert {item["check"] for item in report["checks"]} >= {
        "dataset_content_hash",
        "config_hash",
        "run_id",
        "result_hash",
        "stored_tables_hash",
        "stored_metrics_hash",
    }


def test_verification_notices_a_fill_that_was_edited_after_the_run(
    synthetic, synthetic_dir, tmp_path
):
    _, run_dir = execute_run(synthetic, _config(), tmp_path, dataset_path=str(synthetic_dir))
    path = run_dir / "tables" / "fills.parquet"
    fills = pl.read_parquet(path)
    edited = fills.with_columns(
        pl.when(pl.col("fill_id") == fills["fill_id"][0])
        .then(pl.col("price_e4") - 500)
        .otherwise(pl.col("price_e4"))
        .alias("price_e4")
    )
    edited.write_parquet(path)

    report = verify_run(run_dir)

    assert report["verified"] is False
    failed = [item["check"] for item in report["checks"] if not item["ok"]]
    assert failed == ["stored_tables_hash"]


def test_verification_notices_edited_metrics(synthetic, synthetic_dir, tmp_path):
    _, run_dir = execute_run(synthetic, _config(), tmp_path, dataset_path=str(synthetic_dir))
    path = run_dir / "metrics.json"
    document = json.loads(path.read_text())
    document["metrics"]["total_return"] = 0.5
    path.write_text(json.dumps(document))

    report = verify_run(run_dir)

    assert [item["check"] for item in report["checks"] if not item["ok"]] == ["stored_metrics_hash"]


def test_verification_against_different_data_fails_without_pretending_to_rerun(
    synthetic, synthetic_dir, tmp_path
):
    _, run_dir = execute_run(synthetic, _config(), tmp_path / "runs")
    other_dir = write_dataset(generate_dataset(SyntheticSpec(seed=8)), tmp_path / "other")

    report = verify_run(run_dir, other_dir)

    assert report["verified"] is False
    assert [item["check"] for item in report["checks"]] == ["dataset_content_hash"]
    assert report["skipped"]


def _cli(args, hash_seed, cwd):
    environment = {
        **os.environ,
        "PYTHONPATH": str(PROJECT / "src"),
        "PYTHONHASHSEED": hash_seed,
        "TRADING_MODE": "fixture",
    }
    completed = subprocess.run(
        [sys.executable, "-m", "equity_backtest", *args],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_separate_processes_with_different_hash_seeds_produce_the_same_hashes(tmp_path):
    spec = {
        "dataset": "data",
        "backtest": {
            "schema_version": "1.0.0",
            "start_date": "2023-01-02",
            "end_date": "2023-12-29",
            "initial_cash": "20000000",
            "seed": 3,
            "strategy": {
                "name": "momentum_rotation",
                "params": {"lookback": 20, "top_n": 3, "rebalance_every": 5},
            },
            "execution": {
                "slippage_bps": "5",
                "slippage_jitter_bps": "3",
                "max_participation_rate": "0.02",
            },
        },
    }
    (tmp_path / "spec.json").write_text(json.dumps(spec))

    generated = [
        _cli(["gen-fixtures", "--out", f"data{suffix}", "--end", "2023-12-29"], seed, tmp_path)
        for suffix, seed in (("", "1"), ("-again", "2"))
    ]
    assert generated[0]["dataset"]["content_hash"] == generated[1]["dataset"]["content_hash"]

    runs = [
        _cli(["run", "--config", "spec.json", "--out", f"runs-{seed}"], seed, tmp_path)
        for seed in ("1", "2")
    ]
    assert runs[0]["run_id"] == runs[1]["run_id"]
    assert runs[0]["result_hash"] == runs[1]["result_hash"]
    assert runs[0]["fills"] > 50
    for name in ("manifest.json", "metrics.json", "report.json", "report.md"):
        first = (tmp_path / "runs-1" / runs[0]["run_id"] / name).read_bytes()
        second = (tmp_path / "runs-2" / runs[1]["run_id"] / name).read_bytes()
        assert first == second, name

    verified = _cli(["verify", runs[0]["run_dir"]], "3", tmp_path)
    assert verified["verified"] is True
