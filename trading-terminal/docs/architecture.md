# Architecture — Indian Trading Terminal (06/30)

## 1. Layered Design

The terminal follows a clean, offline-first BFF architecture with strict separation between domain invariants, external adapters, persistence, and transport:

```text
cmd/terminal/                CLI entrypoint (serve, demo, report, reset)
internal/
  domain/                    Versioned v1 contracts, error codes, exact paise math,
                             Asia/Kolkata session rules, canonical ticket hash & HMAC seal
  config/                    Fail-closed environment config & host allowlist validation
  observability/             Thread-safe route/error/freshness/correctness metrics & redacted JSON logs
  adapters/                  FixtureProvider (offline embedded v1 fixtures) & PaperAndSandboxExecutor
  store/                     MemoryStore, JSONL WAL FileStore, and database/sql PostgresStore
  services/                  TerminalService orchestration (M1–M4 invariants)
  ws/                        RFC 6455 WebSocket transport & account-scoped Hub
  bff/                       Authenticated HTTP/WS BFF, security headers, rate limiter, static embed
web/
  src/contracts.ts           Authoritative TypeScript v1 contracts mirroring Go structs
  static/                    React 18 accessible terminal UI (index.html, styles.css, terminal.js)
  vendor/                    Pinned local React 18 UMD bundles + MIT licenses
fixtures/v1/                 Embedded synthetic Indian-market fixtures
migrations/                  PostgreSQL DDL schema (001_terminal_schema.sql)
tests/                       unit/, contract/, integration/, scenarios/
```

## 2. Core Data Contracts (`schema_version: "v1"`)

- **`Watchlist`**: Account-scoped list of normalized `Instrument` definitions (`tick_size_paise`, `lot_size`, `allowed_products`, circuit bounds, broker tokens).
- **`QuoteView(as_of, provenance)`**: Preserves `as_of` (source observation UTC timestamp), `ingested_at` (local receive UTC timestamp), `provenance` (`source`, `feed_mode`, `sequence`), nullable `int64` paise prices (`null` when unknown — never coerced to `0`), `freshness` (`FRESH`, `DELAYED`, `STALE`, `UNKNOWN`), `session_state`, and `price_dependent_actions_enabled`.
- **`PortfolioView`**: Account-scoped `Holdings`, `Positions`, and nullable margin/cash balances in exact `int64` paise. Any holding or position carrying a foreign `account_id` fails closed with `FORBIDDEN_ACCOUNT_ACCESS`.
- **`OrderTicket`**: Proposed paper/fixture/sandbox cash-equity order (`BUY`/`SELL`, `LIMIT`/`MARKET`, `CNC`/`MIS`, `quantity`, nullable `limit_price_paise`, `execution_mode`).
- **`RiskPreview`**: Deterministic pre-trade check list (`execution_mode`, `side`, `order_type`, `product_eligibility`, `lot_size`, `quote_freshness`, `tick_size`, `circuit_bounds`, `holdings_check`, `margin_sufficiency`) plus exact paise `ChargeBreakdown` and `MarginRequiredPaise`.
- **`ApprovalReceipt`**: Single-use, expiring receipt carrying `TicketHash` (SHA-256 of canonical ticket terms) and `PreviewDigest` (HMAC-SHA256 over preview ID, account, ticket hash, reference price, margin, charges, mode, and expiry).
- **`OrderBlotterEntry` & `AuditEvent`**: Account-scoped paper/sandbox execution records and append-only, redacted audit history linked by `correlation_id`.

## 3. Safety & Correctness Invariants

1. **Stale quote gating**: Quotes older than `TERMINAL_STALE_MS` (default 30s) or lacking LTP/`as_of` set `price_dependent_actions_enabled=false`. Both UI controls and backend preview/submission enforce `STALE_INPUT`, including when a quote turns stale *after* preview approval.
2. **Account isolation**: Switching accounts resets UI state immediately (`buildAccountSwitchResetState`), re-subscribes WebSocket snapshots to the target `account_id`, and validates `account_id` ownership on every holding, position, preview, receipt, order, and cancel call.
3. **Immutable post-approval terms**: `SubmitOrder` recomputes `CanonicalTicketHash` over the submitted ticket and verifies `VerifyApprovalDigest` in constant time. Any change to quantity, price, side, product, instrument, account, or execution mode fails closed with `PREVIEW_TERMS_MUTATED`.
4. **No blind write retries**: Approval receipts are marked `used=true` atomically before dispatch so ambiguous writes are never duplicated. Safe reads use bounded `RetrySafeRead` with context deadlines.
5. **WebSocket reconnect recovery**: Every initial connection and reconnect (`reconnect=1`) pushes a full account-scoped `snapshot` envelope restoring session state, watchlist, latest quotes, portfolio, and blotter.
6. **Live write prohibition**: `live` and `live_read_only` writes fail closed with `LIVE_WRITE_UNAVAILABLE` at config validation, preview, approval, submission, and executor layers.
