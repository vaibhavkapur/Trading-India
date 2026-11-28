# Operations Runbook — Nifty Statistical Arbitrage Engine

## 1. Setup & Local Execution (Offline)

```bash
cd statistical-arbitrage-engine
make setup           # Creates .venv (if missing), verifies deps, generates deterministic synthetic fixtures
make demo            # Runs strict_block + flag_hypothetical + failure-scenario local demo
make report          # Exports reports/robustness_report.json and reports/stat_arb_runs.duckdb
make check           # Runs lint (ruff + mypy), offline security scan, unit, contract, integration & scenario tests
```

## 2. Mode Configuration

Modes are controlled by `TRADING_MODE` (see `.env.example`):

| Mode | Default | Behavior |
|---|---|---|
| `fixture` | Yes | Fully offline synthetic Parquet/DuckDB fixtures. Used by CI, demo, and default reports. |
| `paper` | No | Paper simulation over validated local fixtures; never submits broker orders. |
| `sandbox` | No | Documented sandbox endpoints only where supported (Upstox order sandbox); write actions remain disabled in this engine. |
| `live_read_only` | No | Fails closed (`PERMISSION_DENIED`) unless `explicit_live_consent=True` and valid credentials are configured; live network fetches are disabled in this offline MVP. |

No live order-execution mode exists in this repository.

## 3. Health & Diagnostics

```bash
make health
```

Returns JSON with `status` (`healthy` or `degraded`), `schema_version`, `trading_mode`, and fixture date coverage.

## 4. Common Failure Diagnosis

| Error Code | Likely Cause | Resolution |
|---|---|---|
| `SOURCE_UNAVAILABLE` | Fixture directory or Parquet files missing. | Run `make setup` to regenerate synthetic fixtures. |
| `INVALID_INPUT` | Tampered Parquet checksum, negative price, or `high < low`. | Regenerate fixtures cleanly or inspect offending input record details. |
| `SCHEMA_VERSION_MISMATCH` | Fixture manifest or config version != `1.0.0`. | Upgrade fixture generator or pin compatible config version. |
| `STALE_INPUT` | Requested `as_of_date` falls outside fixture date range. | Adjust evaluation date range or regenerate fixtures covering the target window. |
| `LOOKAHEAD_VIOLATION` | Bars with `trade_date > train_end` passed to training/fitting, or signal evaluated on `<= train_end`. | Fix caller date slicing; never bypass `assert_no_lookahead`. |
| `INFEASIBLE_MISSING_BORROW` | Short-leg borrow availability or fee is `None` under `strict_block`. | Provide verified SLBM borrow data or explicitly inspect hypothetical mode (`--borrow-policy flag_hypothetical`), noting unverified status. |
| `PERMISSION_DENIED` / `UNSAFE_WRITE_BLOCKED` | Unlisted host, missing consent/credentials, or attempted `place_order`. | Keep broker credentials out of Git; do not invoke write calls in research engine. |

## 5. Local Reset, Data Deletion, and Recovery

- **Reset generated reports & caches**: `make clean` removes `reports/`, `build/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`.
- **Delete synthetic fixtures & DuckDB runs**: `rm -rf fixtures/ reports/*.duckdb reports/*.json`.
- **Full recovery from clean checkout**: Run `make setup && make report` to deterministically reconstruct fixtures (seed `20261128`), DuckDB ledger, and JSON report with identical checksums and results.
- **No user/broker PII or real account data** is persisted by this engine; all logs pass through `redact_value()` before emission.
