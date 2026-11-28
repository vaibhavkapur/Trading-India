# Assumptions, Numerical Evidence, and Unresolved Checks

**Last verified:** 28 November 2026  
**Execution mode:** Offline synthetic `fixture` mode (seed `20261128`)

## 1. Core Modeling Assumptions

1. **Synthetic Offline Data Only**: All instruments (`BANK_ALPHA`, `IT_ALPHA`, etc.), OHLCV bars, exchange holidays, and SLBM borrow availability records in `fixtures/synthetic_v1` are deterministically generated. No real exchange feed, broker response, or employer data is included.
2. **Cash Equities First**: Universe screening is restricted to `NSE_EQ` and `BSE_EQ` segments. `NSE_FO` and derivatives are intentionally excluded from the MVP (`UNSUPPORTED_SEGMENT`).
3. **Point-in-Time Discipline**:
   - Universe eligibility (listing/delisting dates, 5 Cr INR minimum ADV, `<= 5%` missing data ratio, `<= 2%` suspension ratio) is evaluated strictly on `trade_date <= train_end`.
   - Missing values remain `None` and are never coerced to `0`.
   - A 1-trading-day purge gap (`purge_days=1`) separates `train_end` from `test_start`.
4. **Statistical Testing & Multiple-Testing Control**:
   - Hedge ratios (`beta`, `intercept`) are estimated by OLS strictly on `[train_start, train_end]`.
   - Stationarity uses `statsmodels.tsa.stattools.coint` (Engle-Granger MacKinnon p-values accounting for estimated hedge ratio) and residual ADF (`adfuller`).
   - Multiple-testing adjustment defaults to Benjamini-Hochberg FDR at `alpha = 0.05` (Bonferroni also supported).
5. **Conservative Short Availability & Indian Equity Costs** (effective date `2026-11-28`, illustrative research schedule):
   - Brokerage: `3.0 bps` per leg.
   - Securities Transaction Tax (STT): `10.0 bps` buy / `10.0 bps` sell (conservative delivery-rate upper bound).
   - NSE Exchange Transaction Charge: `0.325 bps` per leg.
   - SEBI Turnover Fee: `0.01 bps` per leg.
   - Stamp Duty: `1.5 bps` on buy legs.
   - GST: `18%` on brokerage + exchange txn + SEBI fee.
   - Market Impact / Bid-Ask Slippage: `5.0 bps` one-way per leg.
   - Short Borrow (SLBM): Missing borrow (`None`) blocks short simulation under default `BorrowPolicy.STRICT_BLOCK` (`INFEASIBLE_MISSING_BORROW`), or requires explicit `BorrowPolicy.FLAG_HYPOTHETICAL` tagging trades and reports with `HYPOTHETICAL_SHORT_UNVERIFIED`. Annualized borrow fees above `1200 bps` are flagged `INFEASIBLE_BORROW_COST_EXCESSIVE`.
6. **Non-Profitability Disclaimer**: Synthetic out-of-sample results and block-bootstrap intervals quantify pipeline mechanics and sampling uncertainty only. They are not investment advice or evidence of live profitability.

## 2. Recorded Performance & Numerical Accuracy Evidence

Measured via `make benchmark` (`scripts/benchmark.py`):

- **Environment**: Python `3.9.6`, macOS (`arm64`), `numpy 2.0.2`, `statsmodels 0.14.6`, `polars 1.36.1`, `duckdb 1.4.5`
- **Workload**: Seed `20261128`, `18` synthetic instruments, `420` trading days (`2024-04-01` to `2025-11-25`), `3` walk-forward folds (`180d` train / `1d` purge / `60d` test), `69` total candidate pair evaluations, `200` moving block-bootstrap resamples (`block_size=10`).
- **Observed Timings** (fixture targets set from observed runs — no invented production SLAs):
  - Fixture generation: `~196 ms`
  - Walk-forward pipeline total: `~1,284 ms` (M1 universe: `~270 ms`, M2 cointegration: `~817 ms`, M3–M4 paper backtest: `~74 ms`, M5 robustness + bootstrap: `~122 ms`)
- **Numerical Accuracy (Fold 0 Recovery vs Synthetic Ground Truth)**:
  - `BANK_ALPHA__BANK_BETA` (true `beta = 1.25`): estimated `beta = 1.168011` (`|err| = 0.081989`), `eg_pvalue = 3.58e-6`, BH `adjusted_pvalue = 8.23e-5`, selected `True`.
  - `IT_ALPHA__IT_BETA` (true `beta = 0.85`): estimated `beta = 0.862972` (`|err| = 0.012972`), `eg_pvalue = 3.60e-4`, BH `adjusted_pvalue = 4.14e-3`, selected `True`.
  - `BANK_NOBORR__BANK_NOBORR_X` (true `beta = 1.10`, missing borrow): estimated `beta = 1.003735`, BH `adjusted_pvalue = 0.0422`, selected `True` in M2, then blocked as `INFEASIBLE_MISSING_BORROW` in M4 under `strict_block`.
  - Unrelated negative-control pairs (`PHARMA_*`, `*_GAMMA`): `<= 5%` selection rate across folds; pure-noise 8-asset (28-pair) control selects `<= 1` pair under BH-FDR.

## 3. Unverified External Provider Assumptions & References

**Status: UNVERIFIED OFFLINE** — No live broker or exchange API tests were performed. Before enabling any optional read-only or sandbox adapter, verify entitlements, endpoint versions, fees, SLBM eligibility, and data redistribution rights against official sources:

- Zerodha Kite Connect API: https://kite.trade/docs/connect/v3/
- Upstox Developer API & Sandbox: https://upstox.com/developer/api-documentation/sandbox/
- Groww Trading API (write tools denied): https://groww.in/trade-api/docs
- DhanHQ Developer Docs (write tools denied): https://dhanhq.co/docs/v2/
- SEBI Retail Algo Circular (4 Feb 2025): https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html
- NSE Data Sharing & Usage Policy: https://www.nseindia.in/static/market-data/nse-data-policy
