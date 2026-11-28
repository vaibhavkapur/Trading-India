# Operations Runbook

## 1. Setup & Local Verification

Prerequisites: Go 1.27+ and Python 3 (for offline security/secret scanning). No network access or external database is required for MVP verification.

```bash
cd paper-trading-platform
make setup
make lint
make security
make test
make integration-test
make demo
make report
```

## 2. Configuration & Modes

Copy `.env.example` to `.env.local` if overriding local defaults (never commit `.env` or `.env.local`):

| Variable | Default | Description |
|---|---|---|
| `TRADING_MODE` | `fixture` | `fixture` (offline synthetic), `paper` (local interactive simulation), or `live_read_only` (opt-in GET-only quote polling). Live execution modes are forbidden. |
| `PTP_HTTP_ADDR` | `127.0.0.1:8090` | Localhost bind address for the REST/WebSocket dashboard. |
| `PTP_STALE_THRESHOLD_MS` | `5000` | Maximum quote observation/ingestion age before matching pauses for that instrument. |
| `PTP_READONLY_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Explicit host allowlist enforced by `ReadOnlyHTTPQuoteFeed`. |

Verify credential isolation at any time:
```bash
go run ./cmd/papertrader check-guard
```

## 3. Running the Interactive Dashboard

```bash
make serve
# Open http://127.0.0.1:8090
```

Operational endpoints:
- `GET /api/health` — Mode, live-execution isolation status, IST session phase, ledger hash, and versions.
- `GET /api/metrics` — Order/fill/stale-pause/error counters, per-instrument feed freshness, and recent redacted structured logs.
- `GET /ws` — Real-time WebSocket stream of state snapshots, quotes, stale-feed pauses, order updates, and fills.

## 4. Common Failure Diagnosis

| Error Code | Likely Cause | Action |
|---|---|---|
| `FORBIDDEN_LIVE_CREDENTIAL` | A live broker execution env var (e.g., `KITE_ACCESS_TOKEN`, `UPSTOX_LIVE_TOKEN`, `DHAN_ACCESS_TOKEN`) is set in the shell. | Unset all live broker credentials from your environment before running paper trading. |
| `MARKET_CLOSED` | Order submitted outside NSE/BSE IST trading windows, on a weekend, or on a configured holiday. | Submit orders during `09:00–09:08 IST` (pre-open entry) or `09:15–15:30 IST` (continuous), or pass synthetic IST timestamps in replay fixtures. |
| `STALE_MARKET_DATA` | Latest quote age (`now - observed_at_utc`) or ingest lag exceeds `MaxStaleDuration`. | Matching automatically pauses to prevent fills on stale prices. Feed a fresh quote to resume matching cleanly. |
| `INSUFFICIENT_BUYING_POWER` | Buy order notional plus estimated Indian charges exceeds available `CashPaise`. | Reduce quantity, cancel resting buy orders to release `ReservedCashPaise`, or fund a larger virtual account. |
| `INVALID_LOT_SIZE` / `INVALID_TICK_SIZE` | Quantity not a multiple of instrument `lot_size` (e.g. 75 for synthetic F&O) or limit price not aligned to `tick_size_paise` (5 paise). | Align quantity to contract lot size and limit price to ₹0.05 ticks. |
| `MISSING_CAPABILITY` | Attempted live order placement or PostgreSQL driver connection in offline stdlib build. | Live orders are permanently unsupported. For PostgreSQL persistence, apply `migrations/001_init.sql` and wire a reviewed SQL driver in a separate build tag. |

## 5. Local Reset, Data Deletion & Recovery

- **Reset local caches & generated reports:** `make clean` removes `.cache/` and `out/`.
- **WAL recovery:** When using `FileWALStore`, records are fsynced as newline-delimited JSON. Restarting reads all committed records; `Store.Reset()` deletes the local WAL file cleanly.
- **Data deletion:** Synthetic exported reports (`out/validation.json`) contain no real account or market data and can be removed directly via `rm -rf out/`.
