# Indian Trade Settlement & Reconciliation Engine

**Project:** 07/30 (`trading-india/trade-settlement-reconciliation`)  
**Stack:** Go (stdlib-only, exact fixed-point decimal), PostgreSQL / local append-only file store, CSV & PDF-derived text statement adapters, offline React review UI  
**Execution Mode Default:** `TRADING_MODE=fixture` (100% offline, deterministic, synthetic Indian market fixtures)

Reconciles own-broker trade fills, contract-note line items (CSV & PDF-derived structured text), cash ledger entries, statutory fees, and NSE/BSE segment-specific settlement obligations with explicit exception breaks and tamper-evident review evidence.

## Architecture

```text
CSV / PDF-text statements & fills (SHA-256 content hashed)
        │
        ▼
Normalized Fixed-Point Decimal Ledger (append-only FileStore / PostgreSQL)
        │
        ├──► Versioned NSE/BSE Settlement Calendar (Asia/Kolkata, EQ T+1, T2T gross, EQT0, FO)
        │
        ▼
Exact & Bounded Matching Engine (fee rounding vs mismatch, partial fills, unmatched items)
        │
        ▼
Exception Queue ──► Immutable Hash-Chained Review Evidence ──► Sealed Audit Export (JSON/CSV)
                                                                       │
                                                                       ▼
                                                        Offline React Review Dashboard & HTTP API
```

## Quickstart

```bash
# 1. Build the Go CLI/server offline (GOPROXY=off, zero external Go dependencies)
make setup

# 2. Run full verification suite (lint, unit, contract, race integration/scenarios, security scan, report)
make ci

# 3. Inspect machine-readable validation report & sealed audit bundle
cat .local/report.json

# 4. Launch the offline React review dashboard & HTTP API (after make demo or make report)
make serve
# Open http://127.0.0.1:8087
```

## Implemented vs Planned Scope

### Implemented (MVP M1–M5)
- **Normalized Decimal Ledger & Adapters (`M1`)**: Fixed-point `int64` decimal (`10^-4` INR, zero floating-point drift), explicit `OptionalDecimal` (`null` for unknown values instead of coercing to `0`), CSV trade/contract-note/cash-ledger adapters, PDF-derived structured text contract-note adapter, SHA-256 content-hash idempotent ingestion.
- **Exact & Bounded Matching (`M2`)**: Exact 1-to-1 order/fill matching, aggregated fill matching, explicit `PARTIAL_MATCH`, `PRICE_MISMATCH`, `UNMATCHED_TRADE`, `UNMATCHED_CONTRACT_NOTE`, bounded `FEE_ROUNDING_DIFF` vs material `FEE_MISMATCH`, and `CASH_LEDGER_MISMATCH`.
- **Segment-Specific Settlement Calendar (`M3`)**: Versioned NSE/BSE settlement calendar (`NSE-BSE-CAL-2026.1`, `Asia/Kolkata`), `EQ` (`T+1`), `EQT0` (`T+0`), `T2T` (`T+1_GROSS` unnetted), `FO` (`T+1`), holiday/weekend shift provenance (`HolidayShifts`), and exact **Settled vs Pending Pay-In/Pay-Out vs Net Projected** cash balances.
- **Immutable Review Workflow & Audit Export (`M4`)**: Append-only SHA-256 hash-chained `ReviewEvidence`, fail-closed immutability (PostgreSQL `BEFORE UPDATE OR DELETE` triggers + `FileStore` checksum envelope), tamper-evident JSON/CSV audit bundle exports, structured redacted JSON logs, `/healthz`, `/metrics`, and offline React review UI.
- **Offline Synthetic & Redacted Personal Validation (`M5`)**: Synthetic November 2026 NSE/BSE fixtures, offline PII redaction scrubber (`ingest-redacted`), strict redaction rejection on unredacted PAN/email/phone/secrets, and seeded 2,500-trade performance/accuracy benchmark.

### Planned / Out of Scope for MVP
- **Live broker API smoke tests**: **UNVERIFIED** — no live brokerage account, OAuth token, or network endpoint was accessed. Capability boundaries (`internal/adapters/capabilities.go`) enforce host allowlists, mode checks, and write denials; live read-only adapters require separate credentialed opt-in verification.
- **Stretch Goal (Post-MVP)**: Demat holding statement (CDSL/NSDL CAS) import and corporate action reconciliation with manual evidence review.
- **Permanently Excluded**: Live order execution, automatic balancing trades, funds transfers/payouts, and historical ledger mutation.

## Documentation & Examples

- [Architecture](docs/architecture.md)
- [Operations Runbook](docs/runbook.md)
- [Assumptions & Source Register](docs/assumptions.md)
- [Exact Walkthrough Example](examples/reconciliation_walkthrough.md)
