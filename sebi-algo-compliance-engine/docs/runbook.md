# Operational Runbook — SEBI Retail Algo Compliance Engine

## 1. Local Setup & Verification

```bash
make setup
make lint
make test
make integration-test
make demo
make report
```

All commands above run 100% offline using synthetic fixtures in `fixtures/`. No broker credentials, trading accounts, or network access are required.

## 2. Mode Configuration

Configure `TRADING_MODE` in `.env` (copy from `.env.example`):

| Mode | Outbound Network | Order Writes | Intended Use |
|---|---|---|---|
| `fixture` (default) | Disabled | Simulated offline | CI, deterministic unit/scenario tests, local demo |
| `paper` | Disabled | Simulated offline (blocked by kill switch) | Paper trading strategy validation |
| `sandbox` | Opt-in (`COMPLIANCE_SANDBOX_NETWORK_ENABLED=true`) | Upstox sandbox ONLY (`api-sandbox.upstox.com`); other brokers fail closed | Opt-in Upstox sandbox smoke test |
| `live_read_only` | Read-only (future adapter) | Strictly blocked (`ERR_WRITE_BLOCKED_IN_MODE`) | Read-only posture checks |

Never configure a production brokerage host in `COMPLIANCE_UPSTOX_SANDBOX_BASE_URL` — the dispatcher rejects any host outside `AllowedSandboxHosts`.

## 3. Running the Local HTTP Service

```bash
./bin/compliance-engine serve -fixtures ./fixtures -state ./.local-state -addr 127.0.0.1:8088
```

Endpoints:
- `GET /healthz` — policy count, source freshness ratio, kill-switch status, audit chain integrity
- `GET /metrics` — Prometheus exposition (`compliance_evaluations_total`, `compliance_denials_by_code_total`, `compliance_evaluation_duration_seconds`, gauges)
- `POST /v1/evaluate` — evaluate `OrderContext` (and optionally dispatch in non-live mode)
- `GET /v1/sources` — source register & dated broker capability matrix
- `GET /v1/policies` & `POST /v1/policies/review` — inspect policies & generate M5 change review report
- `POST /v1/kill-switch` — engage/disengage global kill switch (audits every change)
- `GET /v1/audit/verify` — verify full SHA-256 hash chain

## 4. Common Failure Diagnosis

- **`ERR_POLICY_EXPIRED` / `ERR_POLICY_STALE` / `ERR_POLICY_MISSING`**: Check `GET /v1/policies` and `COMPLIANCE_POLICY_MAX_STALENESS`. Add a reviewed, effective-dated policy bundle covering the requested `(broker, mode, exchange)` scope.
- **`ERR_AUDIT_INTEGRITY_FAILED` on boot**: The file `.local-state/audit_log.jsonl` was edited, truncated, or corrupted. Run `./bin/compliance-engine verify-audit -log ./.local-state/audit_log.jsonl` to inspect `failure_at_sequence` and `failure_reason`. Preserve the corrupted file for incident investigation before initializing a new log file.
- **`ERR_SANDBOX_UNSUPPORTED`**: Expected behavior for `zerodha`, `groww`, or `dhan` in `sandbox` mode because no public order sandbox is assumed for those brokers.
- **`ERR_CROSS_BROKER_LIMIT_EXCEEDED`**: Same `investor_entity_id` exhausted its shared OPS budget across multiple brokers within the active time slot. Wait for `window_end_utc`.

## 5. Local Reset, Data Deletion & Recovery

- **Local reset (wipe synthetic local state & reports):**
  ```bash
  make clean
  ```
- **Selective state reset (rate counters only, preserving audit log):**
  ```bash
  rm -f .local-state/rate_windows.json
  ```
- **Data retention & deletion:** Only synthetic fixture data and hashed identifiers (`acct_*`, `entity_*`) are persisted locally. Delete `.local-state/` and `reports/` to remove all local state. If using PostgreSQL (`migrations/001_init.sql`), note that `audit_records` blocks `UPDATE`/`DELETE` via trigger by design; archival requires exporting verified partitions before administrative maintenance.
- **Recovery from unclean shutdown:** Rate windows and kill-switch state use atomic temp-file + rename persistence; the audit log uses `O_APPEND` + `fsync`. Restarting with `COMPLIANCE_VERIFY_AUDIT_ON_BOOT=true` automatically validates the chain before serving traffic.
