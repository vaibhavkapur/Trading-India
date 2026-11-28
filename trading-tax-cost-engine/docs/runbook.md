# Operations Runbook — Indian Trading Tax & Cost Engine

## Setup and offline verification

All commands run offline from `trading-tax-cost-engine/` using Python 3.12 and `uv` (with cached pinned wheels in `requirements.lock`):

```sh
make setup             # create .venv and install pinned dependencies
make lint              # ruff check, ruff format --check, security_scan, secret_scan
make test              # unit + contract tests
make integration-test  # integration + required scenario tests
make demo              # baseline + failure-mode demo on synthetic fixtures
make report            # write machine-readable reports to reports/
make ci                # lint + test + integration-test + report
```

## Configuration and execution modes

Environment variables are documented in `.env.example` (no secrets):

- `TRADING_MODE`: Defaults to `fixture`. Setting `paper`, `sandbox`, or `live_read_only` fails closed at startup with `CAPABILITY_MISSING`. There is no silent fallback to live broker endpoints.
- `TTCE_FIXTURE_ROOT`: Path to synthetic fixtures directory (default `fixtures`).
- `TTCE_DB_PATH`: Local SQLite persistence path (default `.local/tax_cost_engine.sqlite3`).
- `TTCE_INSTRUMENT_MASTER_FIXTURE`: Optional path to sibling `instrument-master-service` manifest (`../instrument-master-service/fixtures/2026-11-27/manifest.json`). Falls back cleanly to `fixtures/instruments.v1.json` if absent.
- `TTCE_API_HOST` / `TTCE_API_PORT`: Loopback bind (`127.0.0.1:8030` by default). Do not expose on `0.0.0.0` without placing an authenticated reverse proxy in front.
- `TTCE_SOURCE_MAX_AGE_DAYS`: Staleness threshold (default `180` days) for `source_register.v1.json` manual verification checks.
- `TTCE_LOG_LEVEL`: `DEBUG`, `INFO`, `WARNING`, or `ERROR`. Logs are single-line redacted JSON on `stderr`.

## Running the local HTTP service

```sh
make serve
```

Verify health, capabilities, and metrics from another terminal:

```sh
curl -s http://127.0.0.1:8030/health | python3 -m json.tool
curl -s http://127.0.0.1:8030/v1/capabilities | python3 -m json.tool
curl -s http://127.0.0.1:8030/v1/metrics | python3 -m json.tool
```

All requests accept and echo `X-Correlation-ID` for log correlation without logging `account_ref`, PAN, or private payloads.

## Common failure diagnosis

| Symptom / Error Code | Cause | Action |
|---|---|---|
| `CAPABILITY_MISSING` on startup | `TRADING_MODE` set to `paper`, `sandbox`, or `live_read_only` | Set `TRADING_MODE=fixture`. Live broker adapters are intentionally unimplemented in this MVP. |
| `MISSING_RATE` / `authoritative=false` | A fee schedule has `null` for a required component (e.g., `dhan` BSE F&O fixture) | Verify official broker/exchange circular, update `fixtures/source_register.v1.json` and `fixtures/fee_schedules.v1.json`, and re-run `make ci`. |
| `SCHEDULE_NOT_FOUND` | Trade date predates all schedules or broker/segment pair not yet configured (e.g., `upstox`) | Add an effective-dated `FeeSchedule` with a verified `source_id` entry. |
| `LOT_SHORTFALL` | Equity delivery sell exceeds prior buy inventory | Supply opening carry-forward lots from prior financial years before running the FY ledger. |
| `STALE_INPUT` | `verified_on` in `source_register.v1.json` exceeds `TTCE_SOURCE_MAX_AGE_DAYS` | Re-verify tariff sheets and statutory circulars against official sources and update `verified_on`. |

## Local reset, data deletion, and recovery

- **Local reset**: `make clean` removes `.local/`, `reports/`, and caches without touching checked-in fixtures or examples.
- **SQLite data deletion**: Delete `.local/tax_cost_engine.sqlite3` or call `LocalLedgerStore.purge_all()`. All persisted tables (`charge_breakdowns`, `realized_pnl_events`, `reconciliation_reports`, `fy_summary_reports`) can be rebuilt deterministically from source trade ledgers and fixtures.
- **Redacted contract notes**: Always pass raw text through `redact_contract_note_text()` before saving locally, and never commit real contract notes, PANs, client IDs, or non-synthetic ISINs to Git (`make security` blocks them in CI).
