# Operations Runbook — Indian Trade Settlement & Reconciliation Engine

## 1. Local Setup & Mode Configuration

Copy `.env.example` to `.env` for local overrides (never commit `.env` or real credentials):

```bash
cp .env.example .env
make setup
```

Supported `TRADING_MODE` values:
- `fixture` (default): 100% offline synthetic fixtures and local storage.
- `paper`: offline reconciliation against paper OMS fills.
- `sandbox`: permitted only for documented broker sandbox endpoints (e.g., Upstox sandbox) with explicit allowlist and credentials.
- `live_read_only`: read-only ingestion with explicit user consent and verified entitlements. **Live execution modes are rejected with `PERMISSION_DENIED`.**

## 2. Running Offline Demo, Report, and Dashboard

```bash
# Run full offline CI gate (lint, unit/contract, race integration/scenarios, security scan, report)
make ci

# Generate machine-readable report and sealed audit bundle
make report

# Start local HTTP API and offline React review dashboard
make serve
# Inspect health & metrics:
curl -s http://127.0.0.1:8087/healthz
curl -s http://127.0.0.1:8087/metrics
```

## 3. PostgreSQL Setup (Optional)

When switching `RECON_STORE_DRIVER=postgres`:
1. Configure standard `libpq` environment variables (`PGSERVICE` or `PGHOST`/`PGPORT`/`PGDATABASE`/`PGUSER` + `~/.pgpass` or peer auth). Never pass database passwords in command-line arguments.
2. Apply schema migration:
   ```bash
   psql -v ON_ERROR_STOP=1 -f migrations/001_init.sql
   ```
3. Run CLI/server with `--store postgres`.

## 4. Optional Offline Personal Statement Validation

To validate your own exported CSV statements strictly offline without leaking PII:
```bash
./.local/recon ingest-redacted --data-dir .local/private-recon --file /path/to/local_trades.csv
```
`ingest-redacted` scrubs PAN numbers, emails, phone numbers, and secret tokens locally before hashing and writing into `.local/private-recon` (gitignored). Never place personal statements inside `fixtures/` or commit `.local/`.

## 5. Common Failure Diagnosis

| Error Code | Meaning | Remediation |
|---|---|---|
| `INVALID_INPUT` | Malformed CSV/PDF-text row, schema mismatch, or invalid decimal (>4 fractional digits). | Inspect field name in error message; verify source file formatting. |
| `STALE_INPUT` | Trade date falls outside settlement calendar `[effective_from, effective_to]`. | Load updated versioned NSE/BSE settlement calendar JSON. |
| `REDACTION_VIOLATION` | Unredacted PAN, email, phone, or secret token detected on strict import. | Redact source file or use `ingest-redacted` for local offline scrubbing. |
| `IMMUTABLE_RECORD` | Attempted overwrite of an existing trade/contract line/cash entry or closed break. | Append a new immutable `ReviewEvidence` note instead of modifying history. |
| `UNSAFE_WRITE_BLOCKED` | Attempted balancing trade or broker write action. | Expected fail-closed behavior; engine is strictly read-only. |
| `UNSUPPORTED_CAPABILITY` | Broker/mode/segment/resource is unsupported in dated capability matrix. | Check `/api/v1/capabilities`; do not silently fall back to production hosts. |
| `SOURCE_UNAVAILABLE` | Store file corrupt (checksum mismatch) or PostgreSQL unreachable. | Verify disk integrity or restore from latest sealed audit export / backup. |

## 6. Local Reset, Data Deletion & Recovery

- **Local Reset (Fixture/Demo Data)**:
  ```bash
  make clean
  ```
- **Private Data Deletion**:
  Remove any local private store directory (`rm -rf .local/private-recon`) and securely delete temporary redacted exports when no longer required.
- **Recovery from Corrupt Local Store**:
  Because `FileStore` wraps state in a SHA-256 integrity envelope and writes atomically via temp-file + `fsync` + `rename`, partial writes never corrupt the committed file. If external tampering triggers checksum failure, re-ingest immutable raw statements (re-running reconciliation yields identical deterministic `RunID` and `BreakID`s) and replay sealed audit bundle evidence.
