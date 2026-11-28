# Indian Smart Order Router — Operational Runbook

## 1. Setup and Verification (Offline)

No external network access, broker credentials, or database deployment is required to build, test, or demonstrate the MVP.

```bash
cd smart-order-router
make setup             # Build local binary (.cache/sor) with GOPROXY=off
make lint              # gofmt check + go vet ./...
make security          # Offline dependency, core-network-isolation, and secret scan
make test              # Unit and contract test suites
make integration-test  # Integration and required scenario test suites
make demo              # Run end-to-end synthetic demo + failure scenarios + corpus replay
make report            # Export machine-readable validation report to out/validation.json
make ci                # Run full offline verification pipeline
```

## 2. Mode Configuration

Configure via environment variables (see `.env.example`; never commit a `.env` file):

| Variable | Default | Allowed / Notes |
|---|---|---|
| `TRADING_MODE` | `fixture` | `fixture`, `paper`, `sandbox`, `live_read_only`. Live execution is forbidden. |
| `SOR_BIND_ADDR` | `127.0.0.1:8082` | Loopback address for `sor serve`. |
| `SOR_FIXTURES_DIR` | `fixtures` | Directory containing versioned synthetic fixture JSON files. |
| `SOR_JOURNAL_PATH` | `out/journal.jsonl` | Durable append-only JSONL journal for restart recovery. |
| `SOR_EVAL_TIMEOUT_MS` | `250` | Per-request evaluation deadline in milliseconds. |

To start the local HTTP server in fixture/paper mode:

```bash
TRADING_MODE=paper ./.cache/sor serve
```

Endpoints:
- `GET /healthz` — JSON readiness, execution mode, loaded fixture counts, and `live_execution_enabled: false`.
- `GET /metrics` — Prometheus text exposition (`sor_route_requests_total`, `sor_route_decisions_total`, `sor_errors_total`, `sor_dispatch_outcomes_total`, `sor_ambiguous_ack_locks_total`, `sor_rate_limit_blocks_total`, `sor_route_duration_microseconds_*`, `sor_quote_freshness_ms_max`).
- `POST /v1/route` — Evaluates a `RouteRequest` JSON payload and returns an explainable `RouteDecision`.
- `POST /v1/execute` — Evaluates and simulates paper dispatch, returning `{decision, execution_report}`.

## 3. Common Failure Diagnosis

| Error Code | Root Cause | Operator Action |
|---|---|---|
| `ERR_STALE_QUOTE` | `evaluation_time_utc - exchange_time_utc > max_quote_age_ms` or future clock skew `> 250ms` | Inspect market-data aggregator clock sync and feed freshness before retrying. |
| `ERR_INSUFFICIENT_MARGIN` | Available margin < required margin + estimated charges | Verify margin snapshot freshness; reduce order quantity or fund margin outside the router. |
| `ERR_UNKNOWN_VALUE` | Null/missing margin, bid/ask/last price, or broker health metric | Fail closed; inspect upstream provider adapter for incomplete payload. |
| `ERR_RATE_LIMIT_EVASION_BLOCKED` | Global cross-broker entity rate window exhausted | Do NOT add accounts or override broker weights to bypass; wait for the rate window to reset. |
| `ERR_AMBIGUOUS_ACK_NO_REROUTE` | Prior write dispatch timed out with unknown outcome | Order is locked in `UNKNOWN_PENDING_RECONCILIATION`. Query the broker order book out-of-band, then call `Reconcile(clientOrderID, confirmed, brokerOrderID)`. Never route the same order to another broker while locked. |
| `ERR_MISSING_CAPABILITY` | Broker account lacks segment, venue, product, or order-type support | Verify broker capability matrix in `fixtures/accounts.json` or live entitlement metadata. |
| `ERR_PERMISSION_DENIED` | Account suspended, unverified entitlement/static IP, or write attempted in `live_read_only` | Confirm execution mode and verified broker onboarding requirements. |

## 4. Local Reset, Data Deletion, and Recovery

- **Clean local build/output artifacts**: `make clean` removes `.cache/` and `out/` (including `out/journal.jsonl` and `out/validation.json`).
- **Restart recovery**: When restarting `sor serve`, `FileJournalStore` automatically replays `SOR_JOURNAL_PATH` on startup so all `UNKNOWN_PENDING_RECONCILIATION` locks and idempotent `client_order_id` states are restored before serving requests.
- **PostgreSQL schema**: Optional durable SQL schema is provided in `db/migrations/001_init.sql` for future integration with PostgreSQL; the MVP runs self-contained on JSONL without requiring a live Postgres server.
- **Retention & deletion**: Because all MVP data is synthetic, deleting `out/` completely removes generated local state. For any future licensed/read-only runs, follow provider retention limits and purge raw snapshots on schedule.
