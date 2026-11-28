#!/usr/bin/env python3
"""Measure simulator throughput on generated datasets: ``make bench``.

Times dataset generation, the Parquet round trip and one backtest for a few universe
sizes, and writes ``benchmark.json``. The figures are wall-clock times on this machine,
taken once after a warm-up; they are evidence that the demo sizes are comfortable, not a
performance claim.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from equity_backtest.adapters import run_store  # noqa: E402
from equity_backtest.adapters.dataset_io import load_dataset, write_dataset  # noqa: E402
from equity_backtest.adapters.synthetic import SyntheticSpec, generate_dataset  # noqa: E402
from equity_backtest.services.config import BacktestConfig  # noqa: E402
from equity_backtest.services.simulator import run_backtest  # noqa: E402
from equity_backtest.strategies import build_strategy  # noqa: E402

START, END = date(2023, 1, 2), date(2024, 12, 31)


def _config() -> BacktestConfig:
    return BacktestConfig.from_dict(
        {
            "schema_version": "1.0.0",
            "start_date": START.isoformat(),
            "end_date": END.isoformat(),
            "initial_cash": "50000000",
            "seed": 1,
            "strategy": {
                "name": "momentum_rotation",
                "params": {"lookback": 40, "top_n": 5, "rebalance_every": 5},
            },
            "execution": {
                "slippage_bps": "5",
                "slippage_jitter_bps": "2",
                "max_participation_rate": "0.05",
                "order_ttl_sessions": 3,
            },
        }
    )


def _timed(function):
    started = time.perf_counter()
    value = function()
    return value, time.perf_counter() - started


def measure(instruments: int) -> dict:
    spec = SyntheticSpec(seed=7, start=START, end=END, instruments=instruments)
    dataset, generate_seconds = _timed(lambda: generate_dataset(spec))
    with tempfile.TemporaryDirectory() as scratch:
        _, write_seconds = _timed(lambda: write_dataset(dataset, Path(scratch) / "d"))
        loaded, load_seconds = _timed(lambda: load_dataset(Path(scratch) / "d"))
    config = _config()

    def backtest():
        strategy = build_strategy(config.strategy_name, config.strategy_params)
        return run_backtest(loaded, strategy, config)

    result, run_seconds = _timed(backtest)
    again, _ = _timed(backtest)
    sessions = result.metrics["sessions"]
    return {
        "instruments": instruments,
        "sessions": sessions,
        "bar_rows": len(loaded.bars),
        "fills": result.metrics["fills"],
        "generate_seconds": round(generate_seconds, 3),
        "write_parquet_seconds": round(write_seconds, 3),
        "load_and_validate_seconds": round(load_seconds, 3),
        "backtest_seconds": round(run_seconds, 3),
        "sessions_per_second": round(sessions / run_seconds),
        "bar_rows_per_second": round(len(loaded.bars) / run_seconds),
        "repeat_gave_same_result_hash": again.result_hash == result.result_hash,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(ROOT / "reports"))
    parser.add_argument("--sizes", type=int, nargs="+", default=[8, 50, 200])
    args = parser.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    measure(8)  # warm-up: imports, first-use costs
    document = {
        "kind": "benchmark",
        "note": "Single wall-clock measurements on this machine; not a performance claim.",
        "window": {"start": START.isoformat(), "end": END.isoformat()},
        "environment": run_store.environment(),
        "results": [measure(size) for size in args.sizes],
    }
    path = out_dir / "benchmark.json"
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(document["results"], indent=2) + "\n")
    return 0 if all(row["repeat_gave_same_result_hash"] for row in document["results"]) else 3


if __name__ == "__main__":
    sys.exit(main())
