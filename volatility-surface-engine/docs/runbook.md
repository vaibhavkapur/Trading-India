# Operational Runbook — Indian Volatility Surface Engine

## 1. Environment Setup

```bash
cd volatility-surface-engine
cp .env.example .env          # optional; defaults already run safely in fixture mode
make setup                    # creates .venv and installs pinned requirements.lock
make ci                       # runs lint, security scans, unit/contract/integration/scenario tests, demo, report
```

All targets except `make setup` and `make lock` run **100% offline** with no network calls or broker credentials.

## 2. Execution Mode Configuration

Controlled via `TRADING_MODE`:

| Mode | Behavior | Requirements |
|---|---|---|
| `fixture` (default) | Reads offline synthetic fixtures from `VSE_FIXTURE_DIR` (`fixtures/v1`) | None (offline) |
| `paper` | Uses offline fixtures / synthetic snapshots for paper analytics | None (offline) |
| `sandbox` | Fails closed with `MISSING_CAPABILITY` for option-chain reads (no broker exposes a documented sandbox option-chain feed); never silently falls back to production | Explicit sandbox token |
| `live_read_only` | Opt-in read-only provider adapter (currently unverified offline); enforces HTTPS host allowlist, timeout, bounded retries | `VSE_LIVE_READ_ONLY_CONSENT=true`, valid `VSE_PROVIDER_API_KEY` & `VSE_PROVIDER_ACCESS_TOKEN`, verified broker entitlement |
| `live` (prohibited) | Rejected immediately at startup with `CONFIGURATION_ERROR` | Not supported |

Write / order placement tools are permanently blocked at the adapter boundary (`PERMISSION_DENIED`).

## 3. Running Locally

- **CLI Demo:** `make demo` (writes bundles to `reports/demo/`)
- **Validation & Accuracy Report:** `make report` (writes `reports/validation_report.json`, `reports/validation_summary.md`, and Plotly HTML artifacts)
- **Read-Only FastAPI Server:** `make serve` (binds `127.0.0.1:8023` by default)
  - Health check: `GET /health`
  - Metrics: `GET /metrics`
  - Provider capability matrix: `GET /capabilities`
  - Build fixture scenario: `POST /v1/surfaces/scenario/clean`
  - Query IV: `POST /v1/surfaces/{surface_id}/query`
  - Diagnostics: `GET /v1/surfaces/{surface_id}/diagnostics`
  - Interactive plots: `GET /v1/surfaces/{surface_id}/plot?view=3d` (or `smiles`, `json`)

## 4. Common Failure Diagnosis

| Symptom / Error Code | Likely Cause | Action |
|---|---|---|
| `STALE_INPUT` | All quotes in snapshot are older than `VSE_MAX_QUOTE_AGE_SECONDS` (default 30s) | Verify clock sync (`as_of` vs `observation_time` in UTC) or inspect feed lag |
| `INVALID_PRICE` rejections | Quotes below intrinsic, crossed bid>ask, missing bid/ask (`null`), or off-tick prices | Inspect `result.rejections` and `result.rejection_counts`; fix upstream feed or tick metadata |
| `EXTRAPOLATION_REJECTED` | Query strike or maturity lies outside calibrated `[k_min, k_max]` / `[T_min, T_max]` | Keep queries inside observed bounds or explicitly pass `allow_extrapolation=true` and handle the `extrapolated=true` warning |
| `ARBITRAGE_VIOLATION` / `is_arbitrage_free=false` | Butterfly concavity or calendar variance inversion in market quotes or fitted slices | Inspect `GET /v1/surfaces/{id}/diagnostics`; check stale wings, corporate actions/dividends, or mismatched forwards |
| `SPARSE_EXPIRY` warning | Fewer than `VSE_SPARSE_SLICE_THRESHOLD` (7) quotes, wide strike gaps, or missing wings | Check `sparse_diagnostics` uncertainty half-width (`bootstrap_iv_ci95_halfwidth_max`) before downstream risk usage |
| `PERMISSION_DENIED` | Attempted live read-only without consent/token, non-allowlisted host, or blocked write call | Verify `.env`, `VSE_PROVIDER_ALLOWLIST`, and read-only scope |

## 5. Local Reset, Data Retention, and Deletion

- **In-memory store:** `SurfaceEngineService` uses a bounded LRU cache (`max_cached_surfaces=64`). Restarting the server clears all cached surfaces cleanly.
- **Local artifacts:** Generated reports, Plotly HTML files, and caches live under `reports/`, `.pytest_cache/`, `.mypy_cache/`, and `.ruff_cache/`.
- **Clean reset / deletion:** Run `make clean` to delete all generated reports and caches without affecting committed fixtures or source code.
- **No PII or licensed data persisted:** Fixture mode uses exclusively synthetic data. If ever extended to opt-in read-only broker snapshots, verify exchange/broker data retention rights first and never commit raw provider responses to Git.

## 6. Recovery Procedure

1. Run `make clean` to clear stale local reports and caches.
2. Run `make fixtures` to deterministically regenerate `fixtures/v1/*.json` from seed `42`.
3. Run `make ci` to confirm lint, security scans, all test tiers, demo, and validation report pass identically.
