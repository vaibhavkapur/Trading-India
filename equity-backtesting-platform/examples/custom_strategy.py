#!/usr/bin/env python3
"""A strategy written against the Python API, run, stored and verified.

    PYTHONPATH=src python examples/custom_strategy.py [--out runs]

The strategy holds the calmest instruments: the ``hold`` names with the smallest average
absolute daily price change over ``lookback`` sessions. It is here to show the interface,
not because it is a good idea. All results are simulated on synthetic data.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from decimal import ROUND_DOWN, Decimal
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from equity_backtest.adapters.dataset_io import load_dataset, write_dataset  # noqa: E402
from equity_backtest.adapters.synthetic import SyntheticSpec, generate_dataset  # noqa: E402
from equity_backtest.app import execute_run, verify_run  # noqa: E402
from equity_backtest.services.config import BacktestConfig  # noqa: E402
from equity_backtest.strategy import DecisionContext, Strategy, Targets  # noqa: E402


class CalmestNames(Strategy):
    """Equal weight in the least volatile names, re-chosen every ``every`` sessions."""

    strategy_id = "calmest_names"

    def __init__(self, lookback: int = 30, hold: int = 3, every: int = 15) -> None:
        # Everything that changes behaviour goes into params: it is part of the run's identity.
        super().__init__(lookback=lookback, hold=hold, every=every)
        self.lookback, self.hold, self.every = lookback, hold, every

    def on_decision(self, ctx: DecisionContext) -> Targets:
        if ctx.decision_number % self.every:
            return None  # leave the portfolio as it is
        scored = []
        for instrument_id in ctx.tradable():
            # Only bars published by ctx.now are here, restated for splits already known.
            bars = ctx.history(instrument_id, self.lookback + 1)
            if len(bars) <= self.lookback or ctx.data_age_sessions(instrument_id) != 0:
                continue
            moves = [
                abs(Fraction(later.close_e4, earlier.close_e4) - 1)
                for earlier, later in zip(bars, bars[1:])
            ]
            scored.append((sum(moves) / len(moves), instrument_id))
        scored.sort()
        chosen = [instrument_id for _, instrument_id in scored[: self.hold]]
        if not chosen:
            return {}  # an empty mapping means: hold nothing
        weight = (Decimal("0.9") / len(chosen)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
        return {instrument_id: weight for instrument_id in chosen}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", help="where to keep the run (default: a temporary directory)")
    args = parser.parse_args(argv)

    config = BacktestConfig.from_dict(
        {
            "schema_version": "1.0.0",
            "start_date": "2023-01-02",
            "end_date": "2023-12-29",
            "initial_cash": "10000000",
            "seed": 3,
            # The name and parameters recorded for the run come from the strategy object.
            "strategy": {"name": CalmestNames.strategy_id},
            "execution": {
                "fill_policy": "next_open",
                "slippage_bps": "5",
                "max_participation_rate": "0.05",
                "order_ttl_sessions": 2,
            },
        }
    )
    with tempfile.TemporaryDirectory() as scratch:
        out = Path(args.out) if args.out else Path(scratch) / "runs"
        dataset_dir = write_dataset(generate_dataset(SyntheticSpec(seed=7)), Path(scratch) / "data")
        dataset = load_dataset(dataset_dir)

        result, run_dir = execute_run(
            dataset, config, out, strategy=CalmestNames(), dataset_path=str(dataset_dir)
        )
        # A custom strategy is not in the registry, so verification needs a fresh instance.
        verification = verify_run(run_dir, strategy=CalmestNames())

        summary = {
            "simulated": True,
            "run_id": result.run_id,
            "strategy": result.manifest["strategy"],
            "sessions": result.metrics["sessions"],
            "fills": result.metrics["fills"],
            "total_return": result.metrics["total_return"],
            "benchmark_return": result.benchmark.get("benchmark_return"),
            "charges_e4": result.metrics["charges_e4"],
            "reconciled": result.reconciliation["reconciled"],
            "verified": verification["verified"],
            "run_dir": str(run_dir) if args.out else None,
        }
    sys.stdout.write(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return 0 if summary["verified"] and summary["reconciled"] else 3


if __name__ == "__main__":
    sys.exit(main())
