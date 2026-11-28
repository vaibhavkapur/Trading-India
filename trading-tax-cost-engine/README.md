# Indian Trading Tax & Cost Engine

An offline, effective-dated calculator for Indian brokerage and statutory trading charges, realized P&L lot accounting, synthetic/redacted contract note reconciliation, and Financial Year (`April 1 – March 31` IST) tax-reporting inputs.

> **Disclaimer:** This software is a deterministic fee calculator and tax-reporting input generator running on synthetic fixtures. **It is not tax advice or a statutory tax filing.** Confirm tax classifications, turnover rules, exemptions, surcharge, cess, and audit obligations (`Sec 44AB`) with a qualified Chartered Accountant (CA). Live broker APIs were not called and remain unverified.

```text
Trades & Redacted Contract Notes (synthetic fixtures)
  -> Effective-Dated FeeSchedule Lookup (Broker / Exchange / Segment / Side / Date IST)
  -> Exact Decimal ChargeBreakdown (Brokerage, STT, Exchange, IPFT, SEBI, Stamp Duty, DP, GST)
  -> RealizedPnL Lot Ledger (FIFO / LIFO / Weighted Avg + Segment Tax Classification Candidates)
  -> Contract Note Reconciliation (Tolerance & Discrepancy Report + PII Redaction)
  -> FY Summary Export (Tax Reporting Inputs separated from Illustrative Estimates)
```

## Quickstart

All targets run offline on synthetic fixtures with Python 3.12 and `uv`:

```sh
cd trading-tax-cost-engine
make setup             # create .venv and install pinned dependencies
make ci                # ruff lint/format, security/secret scans, all tests, and validation report
make demo              # baseline FY2025-26 demo + missing-rate failure scenario
make serve             # local FastAPI HTTP service on http://127.0.0.1:8030
```

## Implemented vs Planned

| Area | Status | Notes |
|---|---|---|
| M1 — Source register with effective dates & manual verification log | **Implemented (fixture MVP)** | `fixtures/source_register.v1.json` (13 entries, staleness check, SHA-256 provenance) |
| M2 — Exact `Decimal` brokerage/STT/GST/stamp/exchange/IPFT/SEBI/DP calculator | **Implemented** | Configurable rounding rules & GST base; missing rate blocks authoritative total |
| M3 — Realized P&L ledger & tax classification candidates | **Implemented** | `FIFO`, `LIFO`, `WEIGHTED_AVERAGE`; LTCG/STCG split; Sec 48 vs Sec 36(1)(xv) STT handling |
| M4 — Contract note reconciliation & PII redaction | **Implemented** | Component-level diffs, configurable tolerances, PAN/email/phone/UCC scrubber |
| M5 — Indian FY summary export with assumptions & CA review flags | **Implemented** | Separates `tax_reporting_inputs` from `illustrative_liability_estimates` |
| FastAPI read-only/compute HTTP API & SQLite persistence | **Implemented** | `/health`, `/v1/metrics`, `/v1/capabilities`, `/v1/sources`, `/v1/schedules`, `/v1/charges/calculate`, `/v1/pnl/realize`, `/v1/reconcile`, `/v1/reports/fy` |
| PostgreSQL schema DDL | **Documented (`docs/schema.sql`)** | Exact `NUMERIC(20, 6)` + UTC `TIMESTAMPTZ`; offline MVP uses SQLite |
| Live broker API integration (`paper` / `sandbox` / `live_read_only`) | **Planned (fail-closed)** | Refuses to start with `CAPABILITY_MISSING`; write actions unconditionally denied (`PERMISSION_DENIED`) |
| Corporate actions (splits/bonuses/demergers), grandfathering, CA-reviewed UI | **Planned (stretch)** | Flagged for professional review; out of MVP scope |

## Supported Segments & Scenarios

- **Segments**: NSE/BSE Equity Delivery (`CNC`), NSE Equity Intraday (`MIS`), NSE Index Futures (`NRML`), NSE Index Options (`NRML`).
- **Statutory rate transitions**: Pre-Oct-2024 (`2024-04-01`..`2024-09-30`), Finance (No. 2) Act 2024 (`2024-10-01`..`2026-03-31`), and Finance Act 2026 (`2026-04-01`+).
- **Verified scenarios** (`tests/scenarios/test_required_scenarios.py` & `make report`):
  1. 9/9 independently hand-calculated golden fixtures match to the exact paise.
  2. Historical rate changes select the exact effective-dated schedule (`48.54` → `52.01` → `62.01` INR for identical Rs 20,000 NSE options sell across the three statutory regimes).
  3. Buy/sell asymmetry verified (stamp duty buy-only; delivery STT both sides; intraday/F&O STT sell-only; DP charges delivery sell-only).
  4. GST base components and rounding modes are configurable (`3.00` INR default vs `0.55`/`0.56` INR custom base with floor/ceiling rounding).
  5. Missing rate (`dhan` BSE F&O `exchange_txn_rate=null`) blocks authoritative totals (`authoritative=false`, `total_charges=null`, strict `MISSING_RATE`).
  6. FY summary explicitly distinguishes exact `tax_reporting_inputs` from non-authoritative `illustrative_liability_estimates` (`authoritative_tax_liability=false`, slab-dependent business income left `null`).

## Example & Documentation Links

- [Architecture & contracts](docs/architecture.md)
- [Operations runbook](docs/runbook.md)
- [Source register, assumptions & benchmark evidence](docs/assumptions.md)
- [PostgreSQL DDL](docs/schema.sql)
- [Example charge calculation request](examples/sample_charge_request.json)
- [Example FY2025-26 summary report](examples/fy2025_26_summary.json)
- [Example validation report](examples/validation_report.json)
