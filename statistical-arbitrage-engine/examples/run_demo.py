"""Reproducible local demo for Nifty Statistical Arbitrage Engine.

Demonstrates:
1. Synthetic fixture generation & point-in-time liquid universe construction (M1).
2. Walk-forward cointegration recovery & multiple-testing rejection of unrelated pairs (M2).
3. Paper backtest with Indian equity transaction costs & exposure caps (M3-M4).
4. Failure scenarios:
   - Missing borrow assumption blocked under strict_block vs flagged under flag_hypothetical.
   - Stale input date rejected with STALE_INPUT.
   - Unsafe live order write blocked at the broker stub boundary with UNSAFE_WRITE_BLOCKED.
5. Out-of-sample robustness comparison vs naive baselines, regimes, and block-bootstrap intervals (M5 + Stretch).
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from stat_arb.adapters.base import ProviderConfig
from stat_arb.adapters.broker_stub import ALLOWED_HOSTS_BY_PROVIDER, ReadOnlyBrokerStub
from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures
from stat_arb.config import BacktestConfig, BorrowPolicy, ExecutionMode, RunConfig
from stat_arb.errors import StatArbError
from stat_arb.services.reporting import format_text_summary
from stat_arb.services.robustness import run_walk_forward_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description="Run local synthetic stat-arb demonstration")
    parser.add_argument("--fixture-dir", default="fixtures/synthetic_v1")
    parser.add_argument("--seed", type=int, default=20261128)
    args = parser.parse_args()

    fixture_dir = Path(args.fixture_dir)
    if not (fixture_dir / "manifest.json").exists():
        print(f"[demo] Generating synthetic fixtures at {fixture_dir}...")
        generate_synthetic_fixtures(fixture_dir, seed=args.seed)

    adapter = DuckDBFixtureAdapter(fixture_dir)
    try:
        print("=== 1. STRICT_BLOCK WALK-FORWARD RUN (DEFAULT) ===")
        strict_cfg = RunConfig(
            mode=ExecutionMode.FIXTURE,
            seed=args.seed,
            backtest=BacktestConfig(borrow_policy=BorrowPolicy.STRICT_BLOCK),
        )
        strict_res = run_walk_forward_pipeline(adapter, adapter, adapter, strict_cfg)
        print(format_text_summary(strict_res))

        print("\n=== 2. MISSING BORROW SCENARIO: FLAG_HYPOTHETICAL COMPARISON ===")
        hyp_cfg = RunConfig(
            mode=ExecutionMode.FIXTURE,
            seed=args.seed,
            backtest=BacktestConfig(borrow_policy=BorrowPolicy.FLAG_HYPOTHETICAL),
        )
        hyp_res = run_walk_forward_pipeline(adapter, adapter, adapter, hyp_cfg)
        print(
            f"Strict-block hypothetical flag: {strict_res.report.contains_hypothetical_shorts} "
            f"(infeasible in fold 0: {strict_res.report.folds[0].infeasible_pairs})"
        )
        print(
            f"Flag-hypothetical flag: {hyp_res.report.contains_hypothetical_shorts} "
            f"(fold 0 warnings: {hyp_res.report.folds[0].warnings})"
        )

        print("\n=== 3. FAILURE SCENARIO: STALE INPUT BOUNDARY ===")
        try:
            adapter.get_instruments(date(2030, 1, 1))
        except StatArbError as exc:
            print(f"Expected rejection captured: {exc}")

        print("\n=== 4. FAILURE SCENARIO: BROKER WRITE BLOCKED AT BOUNDARY ===")
        stub = ReadOnlyBrokerStub(
            ProviderConfig(
                provider_name="upstox",
                base_url="https://api-sandbox.upstox.com",
                allowed_hosts=ALLOWED_HOSTS_BY_PROVIDER["upstox"],
                explicit_consent=False,
            )
        )
        try:
            stub.place_order({"symbol": "BANK_ALPHA", "qty": 1, "side": "SELL"})
        except StatArbError as exc:
            print(f"Expected write block captured: {exc}")
    finally:
        adapter.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
