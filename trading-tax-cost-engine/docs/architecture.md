# Architecture — Indian Trading Tax & Cost Engine

## Pipeline overview

```text
Synthetic/Redacted Trades & Contract Notes
  -> FixtureProvider / InstrumentMasterAdapter (schema v1.0.0 validation, SHA-256 provenance)
  -> ScheduleCatalog (effective-dated lookup by broker/exchange/segment/product/side/date_ist)
  -> ChargeCalculator (exact Decimal brokerage, STT, exchange, IPFT, SEBI, stamp duty, DP, GST)
       |-- missing rate sentinel (None) -> authoritative=False, total_charges=None (or MISSING_RATE)
  -> LotLedger (FIFO / LIFO / WEIGHTED_AVERAGE, IST holding period, Sec 48 vs Sec 36(1)(xv) STT split)
  -> ContractNoteReconciler (line-by-line variance, configurable tolerances, PII redaction)
  -> FYSummaryExporter (Apr 1 - Mar 31 IST; separates exact tax inputs from illustrative estimates)
  -> LocalLedgerStore (SQLite offline MVP) / PostgreSQL DDL (docs/schema.sql)
  -> FastAPI read-only/compute HTTP service + CLI + Validation Report
```

## Core contracts (`schema_version = "1.0.0"`)

All domain contracts live in `src/tax_cost_engine/domain/models.py` and inherit from `ExactModel` (`extra="forbid"`, `frozen=True`):

1. **`SourceRegister` / `SourceRegisterEntry`**: Dated registry of broker tariff sheets, exchange transaction circulars, and statutory guidance (STT, Stamp Duty, SEBI fees, GST) with `effective_from`, `effective_to`, `verified_on`, and `verification_status`.
2. **`FeeSchedule(broker, exchange, segment, product, side, effective_date, source, ...)`**: Half-open/closed effective date window (`effective_date <= trade_date_ist <= effective_to`). Missing/unknown rates stay `None` and are never coerced to `0`.
3. **`ChargeBreakdown`**: Exact `Decimal` line items (`brokerage`, `stt`, `exchange_txn`, `ipft`, `sebi_fee`, `stamp_duty`, `dp_charges`, `gst`, `total_charges`) serialized as strings in JSON. Tracks `authoritative`, `missing_components`, `blocking_reasons`, `schedule_id`, `schedule_effective_date`, `observed_at_utc`, `ingested_at_utc`, and `execution_mode`.
4. **`Lot` / `LotConsumption` / `RealizedPnL`**: Deterministic lot tracking per `(account_ref, broker, instrument_id, segment, product)`. Preserves both `net_pnl_after_all_charges` and `tax_input_net_gain_excluding_stt`.
5. **`TaxClassificationCandidate`**: Maps realized events to `LTCG_EQUITY_CANDIDATE`, `STCG_EQUITY_CANDIDATE`, `SPECULATIVE_BUSINESS_INCOME_CANDIDATE`, or `NON_SPECULATIVE_BUSINESS_INCOME_CANDIDATE` with explicit `is_tax_reporting_input=True`, `is_authoritative_tax_advice=False`, and `requires_professional_review`.
6. **`ContractNote` / `ReconciliationReport`**: Component-level variance analysis with separate tolerances for general charges (`0.05` INR default) and rupee-rounded STT (`1.00` INR default).
7. **`FYSummaryReport`**: Indian Financial Year (`April 1 – March 31` IST) summary with `tax_reporting_inputs` strictly separated from `illustrative_liability_estimates`.

## Explicit error taxonomy

Defined in `src/tax_cost_engine/domain/errors.py`:

| Error Code | HTTP Status | Meaning |
|---|---:|---|
| `INVALID_INPUT` | 422 | Malformed JSON, float monetary input, invalid FY string, invalid config |
| `CAPABILITY_MISSING` | 501 | Non-fixture `TRADING_MODE` or unimplemented live broker fetch |
| `STALE_INPUT` | 409 | Source register entry older than `TTCE_SOURCE_MAX_AGE_DAYS` when enforced |
| `PERMISSION_DENIED` | 403 | Any broker write/order/payout action attempted at the boundary |
| `SOURCE_UNAVAILABLE` | 503 | Missing fixture file or missing instrument reference |
| `MISSING_RATE` | 422 | Required fee/tax rate is `None`; blocks authoritative total |
| `SCHEDULE_NOT_FOUND` | 404 | No effective-dated schedule covers `(broker, exchange, segment, product, side, date)` |
| `AMBIGUOUS_SCHEDULE` | 409 | Multiple overlapping schedules match the same trade key and date |
| `LOT_SHORTFALL` | 422 | Equity delivery sell exceeds available open inventory |
| `RECONCILIATION_ERROR` | 400 | Contract note reconciliation structural error |

## Persistence and time discipline

- **Monetary arithmetic**: `decimal.Decimal` end-to-end; floats are rejected by Pydantic validators. PostgreSQL schema (`docs/schema.sql`) uses `NUMERIC(20, 6)` and `NUMERIC(12, 8)`.
- **Timestamps and dates**: Execution/ingestion/report timestamps are stored in UTC (`TIMESTAMPTZ` / ISO-8601 `Z`). Effective dates, trade dates, holding periods, and FY windows (`Apr 1 – Mar 31`) are evaluated in `Asia/Kolkata` (`DATE`).
- **Offline MVP store**: SQLite (`LocalLedgerStore`) with deterministic primary keys (`breakdown_id`, `realized_id`, `reconciliation_id`, `report_id`) so restarts and reruns are idempotent.

## Security and boundary isolation

- Core `domain/` has zero network imports (verified by `scripts/security_scan.py`).
- Broker capabilities are isolated behind `BrokerCapabilityGuard`, which denies live calls (`CAPABILITY_MISSING`) and unconditionally blocks write tools (`PERMISSION_DENIED`).
- `RedactedJsonLogger` strips sensitive keys (`account_ref`, `pan`, `access_token`, etc.) and scrubs PAN/email/phone/UCC patterns before writing JSON logs to `stderr`.
