# Nifty Statistical Arbitrage Engine

Walk-forward mean-reversion pairs research engine for Indian cash-equity universes, built with **Python, NumPy, statsmodels, Polars, and DuckDB** on deterministic offline synthetic fixtures.

> **Scope & Safety Notice:** This repository is a **simulation and research engine only** (`TRADING_MODE=fixture` by default). No live broker integration, live order execution, funds transfer, or real market-data redistribution is performed. Broker adapter smoke tests are **unverified offline**; live order placement is unconditionally blocked at the transport boundary.

## Architecture

```mermaid
flowchart LR
    FX["Synthetic NSE/BSE Fixtures\n(Parquet + SHA-256 Manifest)"] --> DB["DuckDB + Polars Adapter"]
    DB --> M1["M1: Point-in-Time\nLiquid Universe"]
    M1 --> M2["M2: Training-Only\nOLS + EG/ADF + BH-FDR"]
    M2 --> M3["M3: Causal Z-Score\n& Exposure Caps"]
    M3 --> M4["M4: SLBM Borrow &\nIndian Equity Costs"]
    M4 --> M5["M5 + Stretch:\nBaselines, Regimes,\nStability & Bootstrap"]
    M5 --> OUT["JSON Report +\nDuckDB Ledger"]
```

See [docs/architecture.md](docs/architecture.md), [docs/runbook.md](docs/runbook.md), and [docs/assumptions.md](docs/assumptions.md) for full details.

## Quickstart

```bash
cd statistical-arbitrage-engine
make setup             # Create .venv, verify dependencies, generate deterministic fixtures
make demo              # Run strict_block + flag_hypothetical + failure scenarios
make report            # Export reports/robustness_report.json and reports/stat_arb_runs.duckdb
make check             # Run ruff, mypy, offline secret/security scan, unit/contract/integration/scenario tests
make benchmark         # Record runtime & beta-recovery accuracy metrics
```

## Implemented vs Planned Scope

| Area | Status | Notes |
|---|---|---|
| **M1 — Point-in-time liquid universe** | Implemented | Sector/segment filters, ADV threshold, missing-data & suspension filters, listing/delisting date awareness (no survivorship bias). |
| **M2 — Training-window cointegration & FDR** | Implemented | Strict `train_end` isolation (`LOOKAHEAD_VIOLATION` guard), OLS hedge ratio, statsmodels Engle-Granger & ADF tests, OU half-life, Benjamini-Hochberg & Bonferroni correction. |
| **M3 — Paper backtest & exposure caps** | Implemented | Causal out-of-sample z-score entry/exit/stop-loss/max-hold rules, gross/net/per-pair exposure caps, exact `Decimal` INR ledger reconciliation. |
| **M4 — Conservative short borrow & Indian costs** | Implemented | Exact `Decimal` INR brokerage, STT, NSE txn charge, SEBI fee, stamp duty, 18% GST, slippage, and SLBM borrow carry; missing borrow blocks (`strict_block`) or flags `HYPOTHETICAL_SHORT_UNVERIFIED`. |
| **M5 — Baselines & regime sensitivity** | Implemented | Comparisons vs equal-weight universe buy-and-hold, naive 1:1 correlation pairs, and cash; low/high volatility and uptrend/downtrend regime slices. |
| **Stretch — Stability & block bootstrap** | Implemented | Rolling OLS beta drift & ADF stability monitor, plus seeded moving block-bootstrap 95% confidence intervals on OOS net return and Sharpe. |
| **Live broker / SLBM feeds** | Planned (unverified stub only) | `ReadOnlyBrokerStub` enforces capability matrix, host allowlist, consent, secret redaction, and blocks `place_order`. No live network calls are made. |

## Sample Verified Fixture Result (`examples/sample_report.json`)

From a clean run with default seed `20261128` (`420` synthetic trading days, `3` walk-forward folds, `BorrowPolicy.STRICT_BLOCK`):

- **Aggregate Gross PnL:** `INR 660,707.70`
- **Aggregate Transaction + Borrow Costs:** `INR 183,068.52`
- **Aggregate Net PnL:** `INR 477,639.18` (`4.85%` OOS net return, `1.6976` annualized net Sharpe, `3.02%` max drawdown across `17` trades)
- **Hypothetical Shorts:** `False` (`BANK_NOBORR__BANK_NOBORR_X` blocked as `INFEASIBLE_MISSING_BORROW` under default `strict_block`)
- **Baselines:** Equal-weight universe `-16.95%`, naive 1:1 correlation pairs `-5.64%`, cash `0.00%`
- **Block-Bootstrap 95% Uncertainty Intervals:** OOS net return `[-0.63%, +11.43%]`, OOS net Sharpe `[-0.22, +3.91]` (intervals straddle zero; synthetic results do not claim live profitability).

See [examples/sample_report.json](examples/sample_report.json) for the complete machine-readable report and assumptions.
