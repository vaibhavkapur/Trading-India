# Runbook — Indian Portfolio Intelligence Agent

## 1. Local Setup & Clean Checkout

```bash
cd portfolio-intelligence-agent
make setup
```

`make setup` creates `.venv` (Python 3.12) and installs pinned runtime and dev dependencies offline when cached locally (falling back to index if online).

## 2. Configuration Modes

Copy `.env.example` to `.env` for local overrides (never commit `.env`):

- `TRADING_MODE=fixture` (default): Offline, deterministic synthetic fixtures under `PIA_FIXTURE_DIR`.
- `TRADING_MODE=live_read_only`: Fail-closed read-only mode requiring:
  1. `PIA_LIVE_CONSENT_GRANTED=true`
  2. Official broker hosts in `PIA_ALLOWED_HOSTS`
  3. Non-empty broker token env vars (`ZERODHA_API_TOKEN`, etc.)
- Any execution/trading mode (`live`, `live_execution`, `production`, `trade`) is rejected immediately with `WRITE_OPERATION_DENIED`.

## 3. Running Verification, Reports & Demo

| Command | Purpose |
|---|---|
| `make lint` | Runs `ruff format --check` and `ruff check` across `src`, `tests`, `scripts` |
| `make test` | Runs unit and contract test suites |
| `make integration-test` | Runs FastAPI/CLI integration tests and all 5 required acceptance scenarios |
| `make security` | Runs static AST security audit (`scripts/audit.py`) and secret/PII scanner (`scripts/check_secrets.py`) |
| `make demo` | Prints Markdown consolidated summaries for `baseline` and `unavailable_broker` |
| `make report` | Exports redacted machine-readable JSON (`reports/validation_report.json`) and Markdown (`reports/validation_report.md`) with benchmark evidence |
| `make evaluate` | Runs M5 evaluation suite (`reports/evaluation_report.json`) verifying grounding, gap recall, determinism, and privacy |
| `make check` | Runs all verification gates end-to-end |
| `make serve` | Starts local FastAPI server + read-only UI on `http://127.0.0.1:8011` |

## 4. Common Failure Diagnosis

- **`SCHEMA_VERSION_MISMATCH` (HTTP 422):** Fixture or upstream adapter sent an incompatible `schema_version`. Check `SCHEMA_VERSIONS` in `src/portfolio_intel/domain/models.py`.
- **`PARTIAL` coverage with `BROKER_UNAVAILABLE`:** One or more brokerage accounts failed or timed out. Inspect `exposure.account_coverage` and `exposure.data_gaps` to see which account(s) were omitted; totals intentionally reflect only reporting accounts.
- **`MISSING_COST_BASIS` data gap:** A broker omitted `average_cost_inr` (common after off-market transfers, IPO allotments, or demat migrations). Unrealized P&L for those shares is intentionally marked `null` (`UNKNOWN`), never `0`.
- **`DUPLICATE_HOLDING_ID` data gap:** A broker snapshot emitted duplicate holding rows or same-account NSE/BSE mirrors. The extra row was deterministically excluded to prevent double counting.
- **`WRITE_OPERATION_DENIED` (HTTP 403):** A caller attempted a mutating operation (`place_order`, `transfer_funds`, etc.). This agent is strictly read-only by design.

## 5. Local Reset, Data Retention & Deletion

- Fixture mode stores no user data and writes only ephemeral reports under `reports/`.
- To clear all generated artifacts and caches:

```bash
make clean
```

- If optional local JSON exports are created outside `reports/`, delete them directly; no database or persistent token store is maintained by this service.
