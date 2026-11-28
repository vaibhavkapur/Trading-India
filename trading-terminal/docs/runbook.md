# Operations Runbook — Indian Trading Terminal (06/30)

## 1. Setup & Mode Configuration

Copy `.env.example` to `.env` (never commit `.env`) or export variables before running `make serve`:

| Variable | Default | Purpose |
|---|---|---|
| `TRADING_MODE` | `fixture` | `fixture`, `paper`, `sandbox`, or `live_read_only`. `live` fails closed at startup. |
| `TERMINAL_ADDR` | `127.0.0.1:8086` | Local BFF bind address. |
| `TERMINAL_AUTH_TOKEN` | `local-dev-session-token` | Session token (minimum 12 chars) for Bearer/Header/Cookie auth. |
| `TERMINAL_HMAC_SECRET` | `local-dev-approval-seal-key` | HMAC-SHA256 signing key (minimum 12 chars) for `ApprovalReceipt` seals. |
| `TERMINAL_STORE_DRIVER` | `memory` | `memory`, `file` (JSONL WAL), or `postgres` (requires `DATABASE_URL`). |
| `TERMINAL_STORE_PATH` | `./build/state.jsonl` | File path when `TERMINAL_STORE_DRIVER=file`. |
| `TERMINAL_FIXED_NOW` | `2026-11-27T04:45:00Z` | Fixed UTC clock for deterministic demos; set `live` for wall-clock UTC. |
| `TERMINAL_FRESH_MS` / `TERMINAL_STALE_MS` | `5000` / `30000` | Freshness classification thresholds in milliseconds. |
| `UPSTOX_SANDBOX_ENABLED` | `false` | Must be `true` to allow Upstox sandbox mode; host must be in `UPSTOX_SANDBOX_HOST_ALLOWLIST`. |

## 2. Health, Metrics, and Redacted Logs

- **Health probe:** `GET /healthz` returns `status`, `trading_mode`, `store_driver`, `live_writes: false`, and active IST `session` state.
- **Metrics endpoint:** `GET /api/v1/metrics` (authenticated) reports request counts, p95/avg/max latencies per route, failure counts by `ErrorCode`, quote freshness coverage, WebSocket active/reconnect/snapshot counts, and correctness-block counters (`stale_quote`, `term_mutation`, `live_write`, `account_leak`, `unsupported_sandbox`).
- **Structured logs:** Written to stderr as JSON with `correlation_id` and non-reversible `account_ref` (`acct_<12-hex>`). Tokens, secrets, passwords, cookies, and raw account IDs are scrubbed via `observability.RedactValue`.

## 3. Common Failure Diagnosis

| Error Code | HTTP | Cause & Action |
|---|---|---|
| `UNAUTHORIZED` | 401 | Missing/invalid `Authorization: Bearer`, `X-Terminal-Session`, or `terminal_session` cookie. Re-authenticate via `POST /api/v1/auth/session`. |
| `STALE_INPUT` | 409 | Quote age exceeded `TERMINAL_STALE_MS` or LTP/`as_of` missing. Wait for a fresh tick or refresh fixture clock before re-previewing. |
| `PREVIEW_TERMS_MUTATED` | 409 | Order fields changed after `ApprovePreview` or HMAC seal tampered. Generate a new `RiskPreview` and `ApprovalReceipt`. |
| `APPROVAL_EXPIRED` / `APPROVAL_ALREADY_USED` | 409 | Receipt TTL elapsed (`TERMINAL_APPROVAL_TTL_SECONDS`) or receipt already consumed. Re-run preview + approval. |
| `UNSUPPORTED_CAPABILITY` | 501 | Requested `sandbox` mode on a broker without documented sandbox support (Zerodha/Groww/DhanHQ) or `UPSTOX_SANDBOX_ENABLED=false`. |
| `LIVE_WRITE_UNAVAILABLE` | 403 | Attempted `live` or `live_read_only` write. Permanently disabled by policy. |
| `SOURCE_UNAVAILABLE` | 503 | Upstream market data or portfolio adapter returned an outage error. Check upstream health and retry reads only. |
| `RATE_LIMITED` | 429 | Exceeded `TERMINAL_RATE_LIMIT_PER_MIN` per client host. |

## 4. Local Reset, Data Deletion, and Recovery

- **Memory store:** Restarting `terminal serve` resets all in-memory previews, receipts, blotter entries, and audit logs.
- **File store (`TERMINAL_STORE_DRIVER=file`):**
  - Recovery: Restarting replays `TERMINAL_STORE_PATH` JSONL WAL deterministically, preserving blotter orders, audit sequence, and consumed-receipt flags.
  - Data deletion / reset: Run `make reset` (removes `TERMINAL_STORE_PATH`) or `make clean` (removes `build/`, `out/`, `reports/`).
- **PostgreSQL store:** Apply `migrations/001_terminal_schema.sql`; reset disposable dev databases via `PostgresStore.Reset` (`TRUNCATE ... RESTART IDENTITY`). Never store real customer holdings, contract notes, or live broker tokens in dev databases.
