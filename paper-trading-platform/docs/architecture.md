# Architecture & Data Contracts

## 1. System Overview

The Indian Paper Trading Platform is organized into modular Go packages under `internal/` with a single CLI/HTTP entrypoint under `cmd/papertrader/`:

| Package | Responsibility |
|---|---|
| `internal/domain` | Versioned data contracts (`PaperAccount`, `SimOrder`, `SimFill`, `LedgerEntry`, `FillModelVersion`, `Instrument`, `Quote`), exact integer INR paise arithmetic, error codes, and the fail-closed live-credential guard. |
| `internal/ledger` | Immutable append-only double-entry journal (`ASSET:CASH`, `ASSET:CASH_RESERVED`, `ASSET:INVENTORY:<id>`, `EQUITY:CAPITAL`, `EXPENSE:CHARGES`, `INCOME:REALIZED_PNL`) with SHA-256 hash chaining and null-preserving mark-to-market valuation. |
| `internal/session` | Effective-dated NSE/BSE trading session evaluator in `Asia/Kolkata` (UTC+05:30) with weekend and holiday closures. |
| `internal/charges` | Effective-dated integer-paise Indian transaction cost calculator (brokerage, STT, NSE/BSE exchange txn, SEBI fee, stamp duty, 18% GST). |
| `internal/engine` | Deterministic order validation, buying-power/inventory reservation, latency-gated & liquidity-constrained matching, partial fills, cancellations, stale-data pause/resume, and event broadcast. |
| `internal/adapters` | `FixtureQuoteFeed` (offline) and opt-in `ReadOnlyHTTPQuoteFeed` (`live_read_only`, GET-only, host allowlist, bounded retries, write calls explicitly blocked with `MISSING_CAPABILITY`). |
| `internal/store` | `Store` persistence boundary with `MemoryStore`, durable `FileWALStore` (JSONL + fsync), and `PostgresAdapterBoundary` paired with `migrations/001_init.sql`. |
| `internal/replay` | Reproducible scenario runner, multi-model slippage comparison, and machine-readable `ValidationReport` generator. |
| `internal/observability` | Redacting structured JSON logger with correlation IDs and thread-safe telemetry counters/freshness map. |
| `internal/server` + `web` | REST API, zero-dependency RFC 6455 WebSocket broadcaster, and embedded offline P&L dashboard. |

## 2. Key Data Contracts

All contracts carry explicit `schema_version` identifiers and stable IDs:

- `ptp.paper_account/v1` (`PaperAccount`): Cash, reserved cash, buying power, realized P&L, nullable unrealized P&L (`*Paise`), nullable equity (`*Paise`), total charges, ledger sequence, and SHA-256 `ledger_hash`.
- `ptp.sim_order/v1` (`SimOrder`): Order intent, `mode`, `fill_model_version`, `created_at_utc`, `effective_at_utc` (post-latency), `quantity`, `filled_qty`, `remaining_qty`, `reserved_cash_paise`, `status`, and structured `reject_code`/`reject_reason`.
- `ptp.sim_fill/v1` (`SimFill`): Execution quantity, price in paise, gross notional, itemized `ChargeBreakdown`, net cash delta, triggering `quote_id`/`quote_source`/`quote_observed_at_utc`/`quote_ingested_at_utc`, `partial` flag, and `fill_model_version`.
- `ptp.ledger_entry/v1` (`LedgerEntry`): Monotonic `sequence`, balanced `postings` (`sum == 0`), cash and position deltas, `prev_hash`, and `entry_hash`.
- `ptp.fill_model/v1` (`FillModelVersion`): Explicit simulation assumptions (`latency_ms`, `max_participation_pct`, `slippage_bps`, `partial_fill_enabled`, `price_improvement`, `fee_schedule_version`, `session_rule_version`).

## 3. Double-Entry Accounting Invariants

Every monetary state transition emits a balanced `LedgerEntry`:

1. **Account Funding:** `DR ASSET:CASH`, `CR EQUITY:CAPITAL`
2. **Buy Order Reserve:** `DR ASSET:CASH_RESERVED`, `CR ASSET:CASH`
3. **Cancel Release:** `DR ASSET:CASH`, `CR ASSET:CASH_RESERVED`
4. **Buy Fill Settlement:** `DR ASSET:INVENTORY:<instr>` (gross), `DR EXPENSE:CHARGES` (charges), `CR ASSET:CASH_RESERVED` (consumed reserve), `DR/CR ASSET:CASH` (any excess reserve returned or shortfall debited)
5. **Sell Fill Settlement:** `DR ASSET:CASH` (net proceeds), `DR EXPENSE:CHARGES` (charges), `CR ASSET:INVENTORY:<instr>` (cost basis relieved), `CR/DR INCOME:REALIZED_PNL` (gross realized P&L)

At every point in time, `VerifyChain` proves:
- `sequence` is strictly contiguous (`1..N`),
- `entry.PrevHash == prevEntry.EntryHash`,
- `entry.EntryHash == SHA256(canonical(entry))`,
- Global trial balance across all GL accounts equals exactly `0` paise, and
- `GL[ASSET:CASH] == PaperAccount.CashPaise` and `GL[ASSET:CASH_RESERVED] == PaperAccount.ReservedCashPaise`.

## 4. Safety & Isolation Boundaries

- **Mode Allowlist:** Only `fixture` (default), `paper`, and `live_read_only` are accepted. Any other mode fails closed with `PERMISSION_DENIED`.
- **Credential Guard:** `CheckNoLiveCredentials` inspects the environment before engine boot and rejects any live broker execution credential variable with `FORBIDDEN_LIVE_CREDENTIAL`.
- **Transport Isolation:** `ReadOnlyHTTPQuoteFeed` enforces HTTP `GET` only, host allowlists, timeouts, and bounded retries, and rejects `PlaceOrder` with `MISSING_CAPABILITY`.
- **Dashboard Offline Architecture:** The UI under `web/` is a self-contained zero-CDN single-page application embedded in the Go binary via `//go:embed`. It communicates exclusively with local `/api/*` and `/ws` endpoints. If a full React/Vite frontend build is desired in future phases, it can consume the exact same `/api/state`, `/api/orders`, and `/ws` contracts without changing backend code.
