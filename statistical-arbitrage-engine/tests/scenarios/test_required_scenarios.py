"""Project-specific required verification scenarios from plan.md Section 5.

Proves all five required acceptance criteria:
1. Synthetic cointegrated series recovered.
2. Unrelated series not systematically selected.
3. Test window never influences fit.
4. Missing borrow assumption blocks short simulation or flags hypothetical.
5. Transaction costs included.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from stat_arb import SCHEMA_VERSION
from stat_arb.adapters.fixture_adapter import DuckDBFixtureAdapter
from stat_arb.adapters.fixture_generator import generate_synthetic_fixtures
from stat_arb.config import (
    BacktestConfig,
    BorrowPolicy,
    CointegrationConfig,
    ExecutionMode,
    RunConfig,
    UniverseFilterConfig,
)
from stat_arb.domain.contracts import IST_SESSION_LABEL
from stat_arb.services.cointegration import fit_cointegration_batch
from stat_arb.services.robustness import collect_all_trades, run_walk_forward_pipeline
from stat_arb.services.universe import build_point_in_time_universe, screen_pair_candidates

pytestmark = pytest.mark.scenario


def test_scenario_1_synthetic_cointegrated_series_recovered(
    fixture_adapter: DuckDBFixtureAdapter,
) -> None:
    """Scenario 1: Known synthetic cointegrated pairs are recovered with accurate hedge ratios."""
    cfg = RunConfig(mode=ExecutionMode.FIXTURE, seed=20261128)
    result = run_walk_forward_pipeline(fixture_adapter, fixture_adapter, fixture_adapter, cfg)

    # Check fold 0 fits against synthetic ground truth
    fold0_fits = {f.pair_id: f for f in result.fits_by_fold[0]}

    assert "BANK_ALPHA__BANK_BETA" in fold0_fits
    bank_fit = fold0_fits["BANK_ALPHA__BANK_BETA"]
    assert bank_fit.selected is True
    assert bank_fit.adjusted_pvalue <= cfg.cointegration.alpha
    assert abs(float(bank_fit.hedge_ratio.beta) - 1.25) < 0.12

    assert "IT_ALPHA__IT_BETA" in fold0_fits
    it_fit = fold0_fits["IT_ALPHA__IT_BETA"]
    assert it_fit.selected is True
    assert it_fit.adjusted_pvalue <= cfg.cointegration.alpha
    assert abs(float(it_fit.hedge_ratio.beta) - 0.85) < 0.12


def test_scenario_2_unrelated_series_not_systematically_selected(
    fixture_adapter: DuckDBFixtureAdapter,
    tmp_path: Path,
) -> None:
    """Scenario 2: Unrelated random-walk series are not systematically selected under FDR control."""
    cfg = RunConfig(mode=ExecutionMode.FIXTURE, seed=20261128)
    result = run_walk_forward_pipeline(fixture_adapter, fixture_adapter, fixture_adapter, cfg)

    # Unrelated PHARMA pairs and GAMMA pairs should not be systematically selected across folds
    unrelated_pairs = {
        "PHARMA_A__PHARMA_B",
        "PHARMA_A__PHARMA_C",
        "PHARMA_B__PHARMA_C",
        "BANK_ALPHA__BANK_GAMMA",
        "BANK_BETA__BANK_GAMMA",
        "IT_ALPHA__IT_GAMMA",
        "IT_BETA__IT_GAMMA",
    }
    total_unrelated_tests = 0
    total_unrelated_selected = 0
    for fits in result.fits_by_fold.values():
        for f in fits:
            if f.pair_id in unrelated_pairs:
                total_unrelated_tests += 1
                if f.selected:
                    total_unrelated_selected += 1
    assert total_unrelated_tests > 0
    assert (total_unrelated_selected / float(total_unrelated_tests)) <= 0.05

    # Pure-noise synthetic test: 8 independent random walks (28 candidate pairs)
    rng = np.random.default_rng(777)
    n_days = 200
    start = date(2024, 4, 1)
    dates = [start + timedelta(days=i) for i in range(n_days)]
    ingested = datetime(2026, 11, 28, 8, 30, tzinfo=timezone.utc).isoformat()
    noise_rows = []
    inst_rows = []
    for k in range(8):
        sym = f"NOISE_{k}"
        iid = f"NSE_EQ:NOISE{k:04d}"
        inst_rows.append(
            {
                "schema_version": SCHEMA_VERSION,
                "instrument_id": iid,
                "isin": f"IN99990000{k:02d}",
                "exchange": "NSE",
                "segment": "NSE_EQ",
                "trading_symbol": sym,
                "sector": "NOISE",
                "tick_size_inr": "0.05",
                "lot_size": 1,
                "listing_date": "2018-01-01",
                "delisting_date": None,
                "effective_date": dates[-1].isoformat(),
                "source": "noise_test",
                "observation_time_utc": ingested,
                "ingestion_time_utc": ingested,
            }
        )
        px = 1000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.015, size=n_days)))
        for d, p in zip(dates, px):
            p_str = f"{float(p):.2f}"
            noise_rows.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "instrument_id": iid,
                    "trade_date": d.isoformat(),
                    "open_inr": p_str,
                    "high_inr": p_str,
                    "low_inr": p_str,
                    "close_inr": p_str,
                    "adj_close_inr": p_str,
                    "volume": 200000,
                    "turnover_inr": f"{float(p) * 200000:.2f}",
                    "is_suspended": False,
                    "source": "noise_test",
                    "observation_time_utc": ingested,
                    "ingestion_time_utc": ingested,
                    "session_label_ist": IST_SESSION_LABEL,
                }
            )

    noise_dir = tmp_path / "noise_fx"
    noise_dir.mkdir()
    pl.DataFrame(inst_rows).write_parquet(noise_dir / "instruments.parquet")
    pl.DataFrame(noise_rows).write_parquet(noise_dir / "bars.parquet")
    pl.DataFrame(
        [
            {
                "schema_version": SCHEMA_VERSION,
                "instrument_id": r["instrument_id"],
                "effective_date": dates[0].isoformat(),
                "slbm_eligible": True,
                "borrow_available": True,
                "borrow_fee_bps_annual": "250.0",
                "max_short_qty": 100000,
                "recall_risk": "LOW",
                "source": "noise_test",
                "observation_time_utc": ingested,
                "ingestion_time_utc": ingested,
            }
            for r in inst_rows
        ]
    ).write_parquet(noise_dir / "borrow.parquet")
    (noise_dir / "manifest.json").write_text(
        f'{{"schema_version": "{SCHEMA_VERSION}", "mode": "fixture", "source": "noise_test", "files": {{}}}}',
        encoding="utf-8",
    )

    noise_adapter = DuckDBFixtureAdapter(noise_dir, verify_checksums=False)
    try:
        snap = build_point_in_time_universe(
            noise_adapter, noise_adapter, dates[-1], dates[0], UniverseFilterConfig()
        )
        bars = noise_adapter.get_bars_frame(
            [i.instrument_id for i in snap.eligible_instruments], dates[0], dates[-1]
        )
        cands = screen_pair_candidates(snap, bars, dates[0], dates[-1])
        fits = fit_cointegration_batch(
            cands, bars, dates[0], dates[-1], CointegrationConfig(alpha=0.05)
        )
        selected = [f for f in fits if f.selected]
        assert len(cands) == 28
        assert len(selected) <= 1  # False discovery rate controlled
    finally:
        noise_adapter.close()


def test_scenario_3_test_window_never_influences_fit(tmp_path: Path) -> None:
    """Scenario 3: Drastically mutating all prices strictly after train_end leaves CointegrationFit identical."""
    dir_clean = tmp_path / "clean"
    dir_shocked = tmp_path / "shocked"
    generate_synthetic_fixtures(dir_clean, seed=20261128, num_trading_days=300)
    generate_synthetic_fixtures(dir_shocked, seed=20261128, num_trading_days=300)

    clean_adapter = DuckDBFixtureAdapter(dir_clean)
    dates = clean_adapter.get_trading_dates()
    train_start, train_end = dates[0], dates[179]

    # Severely corrupt EVERY bar strictly after train_end in dir_shocked
    bars_df = pl.read_parquet(dir_shocked / "bars.parquet")
    shocked_df = bars_df.with_columns(
        pl.when(pl.col("trade_date") > train_end.isoformat())
        .then(pl.lit("99999.95"))
        .otherwise(pl.col("adj_close_inr"))
        .alias("adj_close_inr")
    )
    shocked_df.write_parquet(dir_shocked / "bars.parquet")

    shocked_adapter = DuckDBFixtureAdapter(dir_shocked, verify_checksums=False)
    try:
        cfg = RunConfig(mode=ExecutionMode.FIXTURE, seed=20261128)

        snap_clean = build_point_in_time_universe(
            clean_adapter, clean_adapter, train_end, train_start, cfg.universe
        )
        snap_shocked = build_point_in_time_universe(
            shocked_adapter, shocked_adapter, train_end, train_start, cfg.universe
        )
        assert snap_clean == snap_shocked

        ids = [i.instrument_id for i in snap_clean.eligible_instruments]
        bars_clean = clean_adapter.get_bars_frame(ids, train_start, train_end)
        bars_shocked = shocked_adapter.get_bars_frame(ids, train_start, train_end)

        cands_clean = screen_pair_candidates(snap_clean, bars_clean, train_start, train_end)
        cands_shocked = screen_pair_candidates(snap_shocked, bars_shocked, train_start, train_end)
        assert cands_clean == cands_shocked

        fits_clean = fit_cointegration_batch(
            cands_clean, bars_clean, train_start, train_end, cfg.cointegration
        )
        fits_shocked = fit_cointegration_batch(
            cands_shocked, bars_shocked, train_start, train_end, cfg.cointegration
        )
        assert fits_clean == fits_shocked
    finally:
        clean_adapter.close()
        shocked_adapter.close()


def test_scenario_4_missing_borrow_blocks_short_or_flags_hypothetical(
    fixture_adapter: DuckDBFixtureAdapter,
) -> None:
    """Scenario 4: Missing borrow blocks short simulation under strict_block and flags hypothetical otherwise."""
    strict_cfg = RunConfig(
        mode=ExecutionMode.FIXTURE,
        seed=20261128,
        backtest=BacktestConfig(borrow_policy=BorrowPolicy.STRICT_BLOCK),
    )
    strict_res = run_walk_forward_pipeline(
        fixture_adapter, fixture_adapter, fixture_adapter, strict_cfg
    )

    # BANK_NOBORR__BANK_NOBORR_X is cointegrated and selected, yet blocked under strict_block
    assert strict_res.report.contains_hypothetical_shorts is False
    noborr_infeasible_folds = [
        fm
        for fm in strict_res.report.folds
        if "BANK_NOBORR__BANK_NOBORR_X" in fm.infeasible_pairs
        and "INFEASIBLE_MISSING_BORROW" in fm.infeasible_pairs["BANK_NOBORR__BANK_NOBORR_X"]
    ]
    assert len(noborr_infeasible_folds) >= 1
    strict_noborr_trades = [
        t for t in collect_all_trades(strict_res) if t.pair_id == "BANK_NOBORR__BANK_NOBORR_X"
    ]
    assert len(strict_noborr_trades) == 0

    # Under FLAG_HYPOTHETICAL, simulation flags hypothetical unverified shorts explicitly
    hyp_cfg = RunConfig(
        mode=ExecutionMode.FIXTURE,
        seed=20261128,
        backtest=BacktestConfig(borrow_policy=BorrowPolicy.FLAG_HYPOTHETICAL),
    )
    hyp_res = run_walk_forward_pipeline(fixture_adapter, fixture_adapter, fixture_adapter, hyp_cfg)
    assert hyp_res.report.contains_hypothetical_shorts is True
    assert any("HYPOTHETICAL_SHORT_UNVERIFIED" in fm.warnings for fm in hyp_res.report.folds)
    hyp_noborr_trades = [
        t for t in collect_all_trades(hyp_res) if t.pair_id == "BANK_NOBORR__BANK_NOBORR_X"
    ]
    assert all(t.is_hypothetical for t in hyp_noborr_trades)


def test_scenario_5_transaction_costs_included(
    fixture_adapter: DuckDBFixtureAdapter,
) -> None:
    """Scenario 5: Realistic Indian equity transaction costs are included and reconciled."""
    cfg = RunConfig(mode=ExecutionMode.FIXTURE, seed=20261128)
    result = run_walk_forward_pipeline(fixture_adapter, fixture_adapter, fixture_adapter, cfg)

    trades = collect_all_trades(result)
    assert len(trades) > 0
    assert result.report.aggregate_total_costs_inr > Decimal("0.00")
    assert result.report.aggregate_net_pnl_inr == (
        result.report.aggregate_gross_pnl_inr - result.report.aggregate_total_costs_inr
    )
    assert result.report.aggregate_net_pnl_inr < result.report.aggregate_gross_pnl_inr

    for trd in trades:
        assert trd.costs.total_cost_inr > Decimal("0.00")
        assert trd.costs.stt_inr > Decimal("0.00")
        assert trd.costs.brokerage_inr > Decimal("0.00")
        assert trd.costs.slippage_inr > Decimal("0.00")
        assert trd.costs.borrow_carry_inr > Decimal("0.00")
        assert trd.net_pnl_inr == trd.gross_pnl_inr - trd.costs.total_cost_inr
