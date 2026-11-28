# Assumptions, Conventions, and Reuse Register

**Last verified (offline):** 28 November 2026

## 1. Indian Index Option Conventions (`NSE:NIFTY`)

| Dimension | Assumption / Convention | Rationale & Verification Note |
|---|---|---|
| Universe (MVP) | `NSE:NIFTY` index options (`CE`, `PE`) | Plan MVP starts with one supported Indian index options universe before extending to `BANKNIFTY` / BSE `SENSEX`. |
| Exercise style | European (`CE` / `PE`) | NSE index options are European-style and cash-settled; Black-76 is exact for European forward options. |
| Currency & money representation | `INR`, exact `Decimal` for strikes, bid/ask/last, tick sizes, forwards, and rates | Eliminates binary floating-point rounding drift on `0.05 INR` tick checks and monetary contracts. |
| Tick size | `0.05 INR` | Enforced via exact Decimal modulo check when instrument master contracts are supplied. |
| Lot size | Effective-dated integer (`75` in synthetic fixtures effective `2026-11-01`) | Stored effective-dated per contract rather than hardcoded globally; re-verify NSE circulars before live use. |
| Expiry close timestamp | `15:30 Asia/Kolkata` (`10:00 UTC`) on `expiry_date` | Matches standard NSE equity derivatives session close; persisted internally in UTC with IST presentation helpers. |
| Day-count convention | `ACT/365F` (`delta_seconds / (365 * 86400)`) | Deterministic continuous time-to-expiry; intraday calendar-time weighting vs trading-hour time is a documented simplification. |
| Missing values | Preserved as `None` (never coerced to `0`) | Quotes with missing bid or ask are explicitly rejected with `INVALID_PRICE` (`missing_bid_or_ask`). |
| Forward derivation | Supplied forward cross-checked against bid-ask weighted put-call parity `F = K + (C - P) / DF`; cost-of-carry fallback `S * exp((r - q) * T)` when parity pairs are unavailable | Surfaces forward/dividend discrepancies transparently as warnings. |
| Risk-free rate & dividend yield | Default `r = 6.50%`, `q = 1.20%` (overridable per expiry in `ExpiryCurveInput`) | Synthetic Indian benchmark T-bill / MIBOR proxy for offline MVP; live deployment requires an explicit yield-curve source. |

## 2. Numerical Model & Diagnostic Assumptions

- **IV Inversion:** Black-76 safeguarded Newton-Raphson + Brent fallback on `[1e-4, 4.0]` with `tol = 1e-10`, `min_vega = 1e-4`, and post-solve reprice check `<= 1e-4 INR`.
- **Smile Parameterization:** Raw SVI total variance $w(k) = a + b(\rho(k - m) + \sqrt{(k - m)^2 + \sigma^2})$ with positivity, Lee wing slope ($b(1 + |\rho|) < 2$), and Durrleman butterfly penalties, weighted by inverse squared IV spread (`1 / max(iv_spread, 1e-4)^2`).
- **Sparse Expiry Fallback & Uncertainty:** Slices with fewer than `7` quotes, narrow log-moneyness span (`< 0.06`), strike gaps (`> 0.05`), or missing wings (`k_min > -0.02` or `k_max < +0.02`) are explicitly flagged `is_sparse=True`. Slices with `3–4` quotes fall back transparently to shape-preserving PCHIP total-variance interpolation. Uncertainty is quantified via deterministic seeded spread-perturbed bootstrap (`64` samples, seed `42`).
- **Arbitrage Diagnostics:** Checked at **both** `market_quotes` stage (discrete call monotonicity, non-uniform call butterfly convexity, raw calendar variance) and `fitted_surface` stage (Durrleman density $g(k) \ge -10^{-6}$, normalized discrete call convexity $\ge -10^{-6}$, calendar variance $\Delta w \ge -10^{-8}$). Violations are always returned in `arbitrage_diagnostics` and never silently masked.
- **Extrapolation Policy:** Rejected by default (`EXTRAPOLATION_REJECTED`). Opt-in queries (`allow_extrapolation=True`) use flat-vol time scaling from the nearest boundary slice and always return `extrapolated=True`, `extrapolation_axes`, and `extrapolation_warning`.

## 3. Reuse of Existing GitHub Foundation

- **Inspected repository:** [`vaibhavkapur/Trading-Derivatives/volatility-surface-engine`](https://github.com/vaibhavkapur/Trading-Derivatives/tree/main/volatility-surface-engine)
- **Pinned commit:** `dac17f72fd2a6f8a6cc7e79eac04f8f4e782ef23`
- **License inspected:** `MIT` (`pyproject.toml`: `license = { text = "MIT" }`)
- **Modules reused directly via pinned package dependency:**
  - `volatility_surface_engine.black76` (Black-76 pricing, no-arbitrage bounds, vega, IV inversion)
  - `volatility_surface_engine.svi` (Raw SVI evaluation, analytic derivatives, Durrleman density, multi-start calibration)
  - `volatility_surface_engine.arbitrage` (Durrleman, call butterfly convexity, and calendar variance verification)
- **Why wrapped rather than forked:** Eliminates duplicated pricing/SVI math while allowing Indian-specific `Decimal` contracts, IST expiry conventions, raw-quote arbitrage diagnostics, sparse-expiry uncertainty, FastAPI endpoints, and provider capability boundaries to evolve cleanly in `india_vol_surface`.

## 4. Provider Integration References & Unverified Items

The following official documentation links were carried from the repository baseline ([portfolio plan](../../PLAN.md), 28 November 2026). **No live broker endpoints, API keys, or brokerage accounts were accessed during this MVP implementation; all provider entries remain `verified_against_live_broker=False`.**

- Zerodha Kite Connect: https://kite.trade/docs/connect/v3/
- Upstox Developer API & Sandbox: https://upstox.com/developer/api-documentation/ and https://upstox.com/developer/api-documentation/sandbox/
- DhanHQ Developer Docs: https://dhanhq.co/docs/v2/
- Groww Trading API: https://groww.in/trade-api/docs
- NSE Market Data Policy: https://www.nseindia.in/static/market-data/nse-data-policy

Before enabling `TRADING_MODE=live_read_only` for any provider:
1. Verify current endpoint versions, option-chain availability, and account API subscription entitlements against official provider docs.
2. Confirm exchange/provider data usage rights for caching, derived surfaces, and retention.
3. Update `PROVIDER_CAPABILITY_MATRIX` with verification date and tested evidence.
