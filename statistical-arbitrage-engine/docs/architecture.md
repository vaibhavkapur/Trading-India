# Architecture — Nifty Statistical Arbitrage Engine

## 1. Pipeline Overview

```mermaid
flowchart LR
    A["Synthetic Fixtures\n(Parquet + SHA-256 Manifest)"] --> B["DuckDBFixtureAdapter\n(Polars + DuckDB SQL)"]
    B --> C["M1: Point-in-Time Universe\n(ADV, Missing Data, Delistings)"]
    C --> D["M2: Cointegration Engine\n(OLS Hedge Ratio, EG/ADF, BH-FDR)"]
    D --> E["M3-M4: Paper Backtest\n(Causal Z-Score, Exposure Caps,\nSLBM Borrow & Indian Costs)"]
    E --> F["M5 + Stretch: Robustness Report\n(Baselines, Regimes, Rolling Stability,\nBlock Bootstrap)"]
    F --> G["Machine-Readable JSON +\nDuckDB Run Ledger"]
    H["ReadOnlyBrokerStub\n(Allowlist, Capability Matrix,\nWrite-Blocked)"] -. "Opt-in / Offline Stub" .-> B
```

## 2. Module Boundaries

| Layer | Modules | Responsibility |
|---|---|---|
| **Domain** | `stat_arb/domain/contracts.py`, `validation.py`, `errors.py` | Immutable versioned contracts (`schema_version="1.0.0"`), exact `Decimal` INR money types, UTC/IST timestamps, null preservation, hard `LOOKAHEAD_VIOLATION` guards. |
| **Adapters** | `stat_arb/adapters/fixture_generator.py`, `fixture_adapter.py`, `broker_stub.py`, `base.py` | Offline synthetic NSE/BSE fixture generation, DuckDB + Polars SQL point-in-time queries with manifest checksum verification, and strictly isolated broker stub enforcing host allowlists, consent, capability matrices, and unconditional order-write denial. |
| **Services (M1–M5)** | `universe.py`, `cointegration.py`, `signals.py`, `borrow_costs.py`, `backtest.py`, `robustness.py`, `reporting.py` | Point-in-time universe screening, training-window-only statsmodels OLS/Engle-Granger/ADF fitting with Benjamini-Hochberg / Bonferroni correction, causal out-of-sample z-score signals, conservative Indian equity cost & SLBM short-borrow modeling, portfolio paper backtest with exact Decimal ledger reconciliation, baseline/regime comparison, rolling stability, and block-bootstrap intervals. |
| **Observability** | `stat_arb/observability.py`, `config.py`, `cli.py` | Correlation-ID structured JSON logging with secret/PII redaction, stage timing/counts/freshness metrics, health check CLI, and fail-closed `TRADING_MODE` validation. |

## 3. Core Contracts

- `PairCandidate`: Deterministic candidate pair (`"{y_symbol}__{x_symbol}"`) constructed strictly from point-in-time eligible instruments on `[train_start, train_end]`.
- `HedgeRatio`: OLS slope (`beta`), intercept, standard error, and $R^2$ estimated strictly on `trade_date <= train_end`.
- `CointegrationFit(train_end)`: Frozen training-window cointegration test results (Engle-Granger & ADF statistics/p-values, multiple-testing adjusted p-value, OU half-life, residual mean/std, and explicit rejection reasons).
- `SpreadSignal`: Causal out-of-sample z-score signal on `trade_date > train_end` using frozen training-window parameters only.
- `FoldMetrics` & `RobustnessReport`: Per-fold and aggregate exact-Decimal PnL, costs, feasibility diagnostics, naive baselines, volatility/trend regime slices, rolling stability points, block-bootstrap 95% confidence intervals, and full assumption list.

## 4. Safety & Leakage Guarantees

1. **Zero Test-Window Leakage**: Every training function checks `assert_no_lookahead(..., train_end)` and `evaluate_signal` enforces `trade_date > fit.train_end`. A purge gap (`purge_days=1`) separates `train_end` from `test_start`.
2. **No Survivorship Bias**: Listing and delisting dates are evaluated strictly as of each fold's `train_end`. Missing prices remain `None` (never coerced to `0`).
3. **Conservative Short Borrow Handling**: Missing borrow assumptions (`borrow_available=None` or `borrow_fee_bps_annual=None`) block short simulation under default `BorrowPolicy.STRICT_BLOCK` (`INFEASIBLE_MISSING_BORROW`), or require explicit `BorrowPolicy.FLAG_HYPOTHETICAL` tagging every affected trade and report with `HYPOTHETICAL_SHORT_UNVERIFIED`.
4. **Fail-Closed Execution Boundary**: `TRADING_MODE` defaults to `fixture`. `live_read_only` requires explicit consent; live order placement is unconditionally blocked (`UNSAFE_WRITE_BLOCKED`).
