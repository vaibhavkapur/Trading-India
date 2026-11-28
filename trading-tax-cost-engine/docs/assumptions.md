# Assumptions, Source Register & Evidence — Indian Trading Tax & Cost Engine

## Important notice

This project is an offline, deterministic fee calculator and tax-reporting input generator built on synthetic fixtures. **It is not tax advice, accounting advice, or a statutory filing tool.** Before relying on any output for Indian income-tax compliance, confirm rates, classifications, turnover definitions, grandfathering, set-off rules, surcharge, cess, and tax-audit thresholds (`Sec 44AB`) with a qualified Chartered Accountant (CA).

## 1. Source register verification log (checked 28 November 2026)

All rates in `fixtures/fee_schedules.v1.json` map to explicit entries in `fixtures/source_register.v1.json`. Public documentation entry points reviewed on **28 November 2026** (synthetic fixture encoding only; live broker APIs were NOT called and remain **unverified**):

| Source ID | Category | Effective Window | Public Reference URL | Key Modeled Rules |
|---|---|---|---|---|
| `src-zerodha-tariff-2024-10` | Broker tariff | `2024-10-01` → open | `https://zerodha.com/charges/` | Delivery ₹0; Intraday/Fut `min(0.03%, ₹20)`; Opt flat `₹20`; DP sell `₹13.50` |
| `src-groww-tariff-2024-10` | Broker tariff | `2024-10-01` → open | `https://groww.in/pricing` | Delivery `0.1%` clamped `[₹5, ₹20]`; DP sell `₹16.50` |
| `src-upstox-tariff-2024-10` | Broker tariff | `2024-10-01` → open | `https://upstox.com/brokerage-charges/` | Tracked in register; schedules omitted to test `SCHEDULE_NOT_FOUND` |
| `src-dhan-tariff-2024-10` | Broker tariff | `2024-10-01` → open | `https://dhan.co/pricing/` | BSE F&O `exchange_txn_rate=null` sentinel to prove fail-closed blocking |
| `src-nse-txn-legacy-2024-04` | Exchange circular | `2024-04-01`..`2024-09-30` | `https://www.nseindia.com/products-services/equity-market-transaction-charges` | Pre-Oct-2024 benchmark: CM `0.00325%`, Fut `0.0019%`, Opt `0.05%`, plus IPFT |
| `src-nse-txn-flat-2024-10` | Exchange circular | `2024-10-01` → open | `https://www.nseindia.com/products-services/equity-market-transaction-charges` | True-to-label flat rates: CM `0.00297%`, Fut `0.00173%`, Opt `0.03503%`; IPFT `0.0001%` / `0.0005%` |
| `src-bse-txn-flat-2024-10` | Exchange circular | `2024-10-01` → open | `https://www.bseindia.com/static/markets/equity/EQReports/transaction_charges.aspx` | BSE Group A/B cash equity `0.00375%` (differential groups XC/XD/XT/Z out of MVP scope) |
| `src-stt-finance-act-2004-pre2024` | Statutory | `2024-04-01`..`2024-09-30` | `https://incometaxindia.gov.in/pages/acts/finance-acts.aspx` | Delivery `0.1%` B/S; Intraday `0.025%` S; Fut `0.0125%` S; Opt `0.0625%` S |
| `src-stt-finance-act-2024` | Statutory | `2024-10-01`..`2026-03-31` | `https://incometaxindia.gov.in/pages/acts/finance-acts.aspx` | Finance (No. 2) Act, 2024: Fut `0.02%` S; Opt `0.10%` S; Exercised `0.125%` B |
| `src-stt-finance-act-2026` | Statutory | `2026-04-01` → open | `https://incometaxindia.gov.in/pages/acts/finance-acts.aspx` | Finance Act, 2026: Fut `0.05%` S; Opt `0.15%` S; Exercised `0.15%` B |
| `src-stamp-duty-isa-2020` | Statutory | `2020-07-01` → open | `https://dor.gov.in/stamp-duty` | Buy-side only: Del `0.015%`, Intraday `0.003%`, Fut `0.002%`, Opt `0.003%` |
| `src-sebi-turnover-2021` | Statutory | `2021-04-01` → open | `https://www.sebi.gov.in/` | `₹10 / crore` (`0.0001%`) across segments |
| `src-gst-18pct-2017` | Statutory | `2017-07-01` → open | `https://www.gst.gov.in/` | `18%` on configurable base (default: brokerage + exchange_txn + ipft + sebi_fee + dp_charges) |

## 2. Modeling assumptions & known limits

1. **Rounding rules**: Default component rounding is 2 decimal places (`ROUND_HALF_UP`). STT defaults to nearest rupee (`precision=0`, `ROUND_HALF_UP`) per Indian statutory STT rounding practice; all component rounding rules and GST base components are configurable per schedule or per request.
2. **Order vs trade-level brokerage & DP charges**: Synthetic fixtures assume one trade per executed order. `TaxCostEngineService.calculate_charges` applies equity delivery sell DP charges once per `(account_ref, broker, trade_date_ist, instrument_id)`. Partial-fill order-level brokerage aggregation across multiple fills of the same `order_id` is noted as future work.
3. **Lot accounting & STT deductibility**:
   - Default lot methodology is `FIFO` (consistent with CBDT Circular 704 / Sec 45(2A) for dematerialized equity holdings). `LIFO` and `WEIGHTED_AVERAGE` are supported for analysis and automatically raise `requires_professional_review=True` on equity delivery.
   - Under the Section 48 proviso, STT is excluded from capital-gains cost of acquisition/transfer (`tax_input_net_gain_excluding_stt`), whereas for business income (intraday speculative and F&O non-speculative), STT is deductible under Section 36(1)(xv).
   - Corporate actions (splits, bonuses, demergers, mergers), Sec 112A pre-31-Jan-2018 grandfathering, off-market transfers, and multi-broker aggregate exemption tracking are out of MVP scope and require CA review.
4. **Illustrative liability estimates**: Clearly flagged `is_illustrative_estimate=True` and `authoritative_tax_liability=False`. Income-slab-dependent buckets (intraday and F&O business income) intentionally leave `assumed_statutory_rate=null` and `estimated_base_tax_inr=null` rather than guessing a tax slab.
5. **Dependencies & reuse**:
   - **Prerequisite `instrument-master-service`**: Integrated via `InstrumentMasterAdapter`, which reads `../instrument-master-service/fixtures/2026-11-27/manifest.json` when present and cleanly falls back to `fixtures/instruments.v1.json` so this project runs standalone without a platform deployment.
   - **Reference `vaibhavkapur/Trading-Software/projects/09-transaction-cost-analysis`**: Not present locally in this offline workspace; its explicit-cost decomposition pattern (separating explicit brokerage/exchange/statutory fees from implicit market-impact/slippage analytics) informed the `ChargeBreakdown` contract without duplicating implicit-TCA code.

## 3. Performance and numerical accuracy evidence

Measured offline by `make report` (`scripts/validation_report.py`):

- **Workload**: 5,000 synthetic NSE cash equity delivery and intraday trades (`seed=42`, exact `decimal.Decimal` arithmetic)
- **Environment**: Python `3.12.15`, `macOS-26.5.1-arm64`, single process, offline fixture mode
- **Observed throughput**: `~16,871 trades/sec` (`0.2964 s` total, `0.0593 ms/trade`)
- **Numerical accuracy**: `0` exact-decimal component-sum conservation violations across all 5,000 trades (`max_rounding_drift_inr = 0.00`), and `9/9` golden fixtures matched to the exact paise.
- **Target guidance**: Treat `>= 5,000 trades/sec` in single-process Python as a regression baseline for fixture CI, not a production SLA.
