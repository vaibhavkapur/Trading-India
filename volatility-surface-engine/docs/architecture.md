# Architecture — Indian Volatility Surface Engine

## 1. Pipeline Overview

The engine processes a versioned Indian index option chain snapshot through five deterministic stages:

```text
ChainSnapshot + InstrumentContracts
   │
   ▼  M1: domain/conventions.py
   │   - Validate UTC timestamps & snapshot freshness (max_quote_age_seconds)
   │   - Compute ACT/365F time-to-expiry to 15:30 Asia/Kolkata (10:00 UTC)
   │   - Cross-check effective-dated contract metadata & 0.05 INR tick alignment
   │   - Reject missing bid/ask (None), crossed quotes, wide spreads, extreme moneyness
   │   - Derive/verify per-expiry forward via bid-ask weighted put-call parity
   │   - Select OTM wings (PE for K < F, CE for K >= F)
   │   → SurfaceInput(as_of, forward, rate) + QuoteRejectionRecord[]
   ▼  M2: domain/iv_solver.py (wraps pinned volatility_surface_engine.black76)
   │   - Enforce strict Black-76 no-arbitrage price bounds
   │   - Safeguarded Newton-Raphson + Brent fallback on [1e-4, 4.0]
   │   - Verify reprice residual <= 1e-4 INR and vega >= 1e-4
   │   - Compute bid/ask IV spreads, inverse-variance weights, and parity residuals
   │   → IVPoint[]
   ▼  M3: domain/smile_fit.py (wraps pinned volatility_surface_engine.svi)
   │   - Primary: multi-start constrained raw SVI total variance w(k)
   │   - Fallback: shape-preserving PCHIP total-variance spline (for 3–4 quote sparse slices)
   │   → SurfaceFit(model, params)
   ▼  M4: domain/diagnostics.py (wraps pinned volatility_surface_engine.arbitrage)
   │   - Pre-fit raw-quote checks: call monotonicity, non-uniform butterfly convexity, calendar variance
   │   - Post-fit checks: Durrleman density g(k) >= 0, discrete call convexity, calendar monotonicity
   │   - Sparse-expiry detection (quote count, k-span, strike gaps, wing coverage)
   │   - Deterministic spread-perturbed bootstrap 95% IV uncertainty bands
   │   → ArbitrageDiagnostic[] + SparseExpiryDiagnostic[]
   ▼  M5: services/{engine,plotting,bundle,api,cli}.py
       - Deterministic surface_id (SHA-256 of canonical slice fits)
       - Strict query boundary: rejects extrapolation by default; explicit labels on opt-in
       - Interactive Plotly 3D surface & 2D smiles + SHA-256 numerical reproduction bundle
```

## 2. Core Data Contracts (`domain/contracts.py`)

All contracts carry explicit `schema_version = "vse.india/v1"` and are validated with Pydantic v2:

| Contract | Purpose | Key Invariants |
|---|---|---|
| `SurfaceInput` | Normalized per-expiry market input (`as_of`, `forward`, `rate`, `discount_factor`, `time_to_expiry_years`) | UTC `as_of` & `expiry_timestamp_utc`, IST presentation strings, exact `Decimal` spot/forward/rate |
| `IVPoint` | Solved implied volatility point with bid/ask IV, spread, vega, weight, and reprice error | `implied_vol > 0`, `reprice_error_inr >= 0`, provenance (`observation_time`, `ingestion_time`, `source`) |
| `SurfaceFit` | Per-expiry calibrated slice (`model`, `params`, RMSE, convergence, `is_sparse`, `uncertainty`) | Captures either SVI `{a,b,rho,m,sigma}` or PCHIP `{k_knots,w_knots}` |
| `ArbitrageDiagnostic` | Explicit record of every detected static arbitrage issue (`stage`, `kind`, `severity`, `magnitude`, `threshold`) | Never suppressed; distinguishes `market_quotes` vs `fitted_surface` |
| `SparseExpiryDiagnostic` | Sparse-slice flags and bootstrap uncertainty metrics | Explicit `sparse_reasons`, `uncertainty_level`, `bootstrap_iv_ci95_halfwidth_max` |
| `SurfaceQueryResponse` | Evaluated IV & total variance at `(expiry, strike/log_moneyness)` | Mandatory `extrapolated`, `extrapolation_axes`, `extrapolation_warning` fields |

## 3. Reuse Boundary

Rather than duplicating option pricing and SVI optimization code, this service pins `Trading-Derivatives/volatility-surface-engine` (`MIT` license, commit `dac17f72fd2a6f8a6cc7e79eac04f8f4e782ef23`) in `pyproject.toml` and `requirements.lock`, and wraps its stateless numerical functions behind Indian-market domain modules:

- `volatility_surface_engine.black76` → called by `domain/iv_solver.py` and `domain/diagnostics.py`
- `volatility_surface_engine.svi` → called by `domain/smile_fit.py`
- `volatility_surface_engine.arbitrage` → called by `domain/diagnostics.py`

All Indian market conventions (`Decimal` INR pricing, 0.05 INR ticks, 15:30 IST expiry, effective-dated NSE contracts, raw-quote arbitrage checks, sparse-expiry uncertainty, FastAPI HTTP layer, and provider capability boundaries) live cleanly in `src/india_vol_surface/`.

## 4. Error Taxonomy (`errors.py`)

Every boundary failure maps to a stable `ErrorCode` and HTTP status:
- `INVALID_INPUT` (422) — malformed schema, naive timestamps, unknown expiries
- `INVALID_PRICE` (422) — missing bid/ask, crossed quotes, tick misalignment, no-arbitrage bound violation
- `STALE_INPUT` (422) — quotes exceeding `max_quote_age_seconds`
- `EXTRAPOLATION_REJECTED` (422) — out-of-domain query when `allow_extrapolation=False`
- `ARBITRAGE_VIOLATION` (422) — strict-mode rejection (`reject_on_arbitrage=True`)
- `CALIBRATION_FAILED` (422) — insufficient valid quotes across all expiries
- `PERMISSION_DENIED` (403) — missing consent/credentials, non-allowlisted host, or blocked write action
- `MISSING_CAPABILITY` (501) — unsupported provider mode (e.g., sandbox option chain)
- `SOURCE_UNAVAILABLE` (503) — missing fixture file or exhausted bounded read retries
- `SURFACE_NOT_FOUND` (404) — unknown `surface_id`

## 5. Observability (`observability.py`)

- **Correlation IDs:** Propagated via `X-Correlation-ID` header or generated (`vse-<12hex>`) without account or private payload identifiers.
- **Structured Redacted Logs:** JSON lines with recursive redaction of tokens, secrets, API keys, passwords, PANs, cookies, and account IDs.
- **Metrics (`/metrics`):** Request totals, success/failure counts by `ErrorCode`, latency mean/p95/max (ms), latest source freshness (s), quote coverage ratio, and correctness flag counters (`arbitrage_violation`, `sparse_expiry`, `rejected_quotes`).
