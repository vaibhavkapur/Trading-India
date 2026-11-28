# Indian Paper Trading Platform

**Project 19/30** (`trading-india/paper-trading-platform`) — A simulated virtual account, double-entry ledger, and deterministic Indian-market fill engine driven by synthetic or optional read-only quotes, **entirely isolated from live broker order execution**.

> **Safety notice:** No live broker execution credentials are accepted, loaded, or supported. Any presence of live broker execution environment variables (e.g., `KITE_ACCESS_TOKEN`, `UPSTOX_LIVE_TOKEN`, `DHAN_ACCESS_TOKEN`, `GROWW_API_KEY`) fails closed with `FORBIDDEN_LIVE_CREDENTIAL`. Paper orders are not real orders.

## Architecture

```text
Synthetic / Read-Only Quotes ──▶ Stale-Data Guard ──┐
                                                    ▼
Paper Order ──▶ Session & Contract Validation ──▶ Matching Engine (Latency / Liquidity / Slippage)
                                                    │
                       ┌────────────────────────────┴────────────────────────────┐
                       ▼                                                         ▼
        Indian Charges Engine (STT/Stamp/Exch/SEBI/GST)          Immutable Double-Entry Ledger (SHA-256)
                       │                                                         │
                       └────────────────────────────┬────────────────────────────┘
                                                    ▼
                              REST + RFC 6455 WebSocket + Offline P&L Dashboard
```

## Quickstart

All builds, tests, demos, and reports run **100% offline** using only the Go standard library (zero third-party Go modules or CDN dependencies).

```bash
cd paper-trading-platform

# Build, lint, security/secret scan, unit/contract/integration/scenario tests, and report
make ci

# Run the deterministic synthetic Indian-market demo
make demo

# Launch the interactive offline WebSocket + P&L dashboard at http://127.0.0.1:8090
make serve
```

## Implemented vs Planned Scope

### Implemented (MVP + Stretch)
- **M1 — Funded Virtual Account & Double-Entry Ledger:** `PaperAccount` in exact integer INR paise (`1 INR = 100 paise`), balanced double-entry journal postings (`sum(debits + credits) == 0`), SHA-256 hash chaining (`PrevHash -> EntryHash`), exact weighted-average cost basis, null-preserving unknown mark-to-market valuations, plus durable `FileWALStore` and reference PostgreSQL DDL (`migrations/001_init.sql`).
- **M2 — Simulated Order Matching:** `MARKET` and `LIMIT` orders with explicit `FillModelVersion` recording latency (`LatencyMs`), top-of-book liquidity participation cap (`MaxParticipationPct`), configurable adverse slippage (`SlippageBps`), price improvement flag, and lot-aligned partial fills with strict quantity conservation.
- **M3 — Indian Market Rules:** `Asia/Kolkata` (IST) exchange session state machine (`PRE_OPEN`, `PRE_OPEN_MATCH`, `CONTINUOUS`, `CLOSING`, `CLOSED`, weekends & holidays), NSE/BSE tick-size and cash/F&O lot-size validation, effective-dated Indian charges breakdown (brokerage, STT, NSE/BSE exchange transaction charges, SEBI fee, stamp duty, 18% GST), and order cancellations releasing reserved cash/shares.
- **M4 — Read-Only Quote Adapter & Stale-Data Guard:** Fail-closed credential isolation guard, offline `FixtureQuoteFeed`, opt-in `live_read_only` `ReadOnlyHTTPQuoteFeed` (GET-only, host allowlist, timeout, bounded retries, explicit `MISSING_CAPABILITY` on write attempts), and per-instrument stale-quote pause/resume.
- **M5 — Deterministic Scenario Replay & Offline Dashboard:** Reproducible scenario replay engine (`make report` -> `out/validation.json`), multi-account & slippage strategy comparison, structured redacted observability logs/metrics, RFC 6455 WebSocket live stream, and zero-CDN embedded HTML/JS P&L dashboard.

### Explicitly Out of Scope / Planned Later
- Live broker order placement, order modification, or funds transfer (permanently excluded from this platform).
- Live PostgreSQL wire driver integration (DDL schema is provided in `migrations/001_init.sql`; `PostgresAdapterBoundary` explicitly returns `MISSING_CAPABILITY` in the offline stdlib build until a reviewed `pgx` adapter is enabled).
- Live broker market-data smoke tests (marked `unverified` in `out/validation.json` until user-consented read-only entitlements are explicitly configured).

## Verification & Deliverables

| Command | Purpose |
|---|---|
| `make setup` | Verify Go toolchain and compile `.cache/papertrader` |
| `make lint` | Check `gofmt` formatting and run `go vet ./...` |
| `make security` | Run offline zero-dependency policy, Go advisory snapshot, and secret scan (`scripts/audit.py`) |
| `make test` | Run unit and contract test suites |
| `make integration-test` | Run File WAL restart, HTTP/WebSocket dashboard, and all 5 required acceptance scenarios |
| `make demo` | Print deterministic synthetic Indian-market demo summary |
| `make report` | Export machine-readable validation & benchmark report to `out/validation.json` |

## Documentation

- [Architecture & Data Contracts](docs/architecture.md)
- [Operations Runbook](docs/runbook.md)
- [Assumptions & Unresolved Verifications](docs/assumptions.md)
- [Reference PostgreSQL Schema](migrations/001_init.sql)
- [Sample Order Payload](examples/sample_order_request.json)
