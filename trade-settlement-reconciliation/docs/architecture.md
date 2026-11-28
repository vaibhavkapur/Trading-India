# Architecture — Indian Trade Settlement & Reconciliation Engine

## 1. Pipeline Overview

```mermaid
flowchart LR
    A["CSV / PDF-Text Statements"] --> B["Adapters & PII Redaction Check"]
    B --> C["Append-Only Store (File / PostgreSQL)\nSHA-256 Idempotency"]
    C --> D["Reconciliation Engine\nExact + Bounded Matching"]
    E["Versioned Settlement Calendar\nNSE-BSE (Asia/Kolkata)"] --> D
    D --> F["Settlement Obligations &\nPending vs Settled Balances"]
    D --> G["Explicit Exception Queue\n(ReconciliationBreak)"]
    G --> H["Immutable Hash-Chained\nReview Evidence"]
    H --> I["Sealed JSON/CSV Audit Export\n& Offline React UI"]
```

## 2. Package Boundaries

| Package | Responsibility |
|---|---|
| `internal/decimal` | Exact fixed-point `int64` arithmetic scaled by `10^4` (0.0001 INR), JSON string encoding, and `OptionalDecimal` to preserve unknown values as `null`. |
| `internal/domain` | Versioned (`v1.0.0`) contracts (`TradeRecord`, `ContractNoteLine`, `CashLedgerEntry`, `SettlementObligation`, `ReconciliationBreak`, `ReviewEvidence`, `SourceArtifact`), deterministic `StableID`, SHA-256 hashing, and structured `DomainError` codes. |
| `internal/adapters` | Offline CSV & PDF-derived text statement parsers, offline PII redaction scrubber (`ParseRedactedTradesOffline`), and dated read-only broker capability matrix (`AdapterGuard`) that fails closed on write actions and unsupported endpoints. |
| `internal/calendar` | Effective-dated NSE/BSE settlement calendar (`Asia/Kolkata`) with segment rules (`EQ`, `EQT0`, `T2T`, `FO`), trading & settlement-only holidays, stale-date rejection (`STALE_INPUT`), and `HolidayShifts` provenance. |
| `internal/reconcile` | Deterministic multi-pass matching (order ID exact -> qty/price exact -> aggregated fills -> partial match -> price mismatch -> unmatched), fee rounding classification vs material fee mismatch, segment settlement obligations, and pending vs settled balances. |
| `internal/store` | `Store` interface with checksum-verified atomic `FileStore` and `PostgresStore` (`migrations/001_init.sql` with `NUMERIC(20,4)`, `UNIQUE(content_sha256)`, and `BEFORE UPDATE OR DELETE` immutability triggers). |
| `internal/review` | Append-only hash-chained `ReviewEvidence` state machine, tamper verification (`VerifyChain`), and SHA-256 sealed JSON/CSV audit export. |
| `internal/obs` | Structured JSON logger with automatic PAN/email/phone/credential redaction, correlation IDs, and operational/correctness metrics registry. |
| `internal/service` | Orchestration layer combining ingestion, reconciliation, review workflow, exports, metrics, and incomplete-input health diagnostics. |
| `internal/api` + `web/` | Stdlib HTTP API with bounded request payloads, fail-closed write endpoints (`403`/`409`), and offline React dashboard (vendored MIT React/ReactDOM). |

## 3. Core Invariants

1. **Zero Floating-Point Monetary Math**: All prices, gross amounts, charges, net obligations, variances, and cash balances use exact `decimal.Decimal` (`int64` × `10^-4`).
2. **Unknown Values Never Coerced to Zero**: Unreported fee components, missing debits/credits, and unmatched observed amounts serialize as `null` (`OptionalDecimal{Set: false}`).
3. **Content-Hash Idempotency**: Every statement artifact is SHA-256 hashed prior to persistence. Re-ingesting the same bytes returns `duplicate: true` with zero duplicate rows.
4. **No Automatic Balancing Trades & No Historical Overwrite**: Both engine (`RequestAutoBalancingTrade`), capability guard (`CheckWriteAction`), store (`OverwriteTrade`), SQL triggers (`reject_historical_mutation`), and HTTP API (`/api/v1/balancing-trade`, `PUT /api/v1/trades/*`) fail closed.
5. **Tamper-Evident Evidence Chain**: Every `ReviewEvidence` record hashes its sequence number, note, reviewer, action, document hash, UTC timestamp, and `previous_evidence_hash`. Any mutation invalidates `VerifyChain`.
