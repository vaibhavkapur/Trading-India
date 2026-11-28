# Architecture — SEBI Retail Algo Compliance Engine

## 1. Pipeline Overview

```mermaid
flowchart LR
    A["OrderContext Proposal"] --> B["Boundary Schema & Input Validation"]
    B --> C["Persistent Kill Switch Guard"]
    C --> D["Effective-Dated Policy Resolver (Fail-Closed)"]
    D --> E["Source Register & Broker Capability Matrix (M1)"]
    E --> F["Auth (BAG) + Static IP + Algo Tag/Reg + Instrument (IMS) Checks (M2)"]
    F --> G["Atomic Shared Rate Gate: Per-Account & Cross-Broker (M3)"]
    G --> H{"Verdict == ALLOW?"}
    H -- Yes --> I["Sandbox / Paper Dispatcher (M4, Never Live)"]
    H -- No --> J["Fail-Closed Denial"]
    I --> K["Immutable SHA-256 Hash-Chained Audit Log (M4)"]
    J --> K
    K --> L["Prometheus /metrics & Redacted JSON Logs"]
```

## 2. Module Boundaries

- `internal/domain`: Versioned contracts (`PolicyVersion`, `SourceRegister`, `OrderContext`, `RateWindow`, `ComplianceDecision`, `AuditRecord`, `KillSwitchState`, `PolicyReviewReport`), stable `ErrorCode` constants, exact fixed-point `Paise` INR representation, `TriState` (`true`/`false`/`unknown`) to avoid coercing unknown values to zero, and UTC / `Asia/Kolkata` helpers.
- `internal/sources` (M1): Loads and validates official SEBI/NSE/BSE/broker regulatory references and the dated broker capability matrix. Computes source freshness coverage ratios.
- `internal/adapters`: Offline versioned fixture providers matching the prerequisite contracts of `broker-authentication-gateway` (`bag.token_metadata/v1`) and `instrument-master-service` (`ims.instrument/v1`). Interfaces (`AuthProvider`, `InstrumentProvider`) allow clean replacement without rewriting core policy logic.
- `internal/policy` (M2, M3, M5): Stores effective-dated `PolicyVersion` bundles with canonical SHA-256 digests, enforces fail-closed resolution (`ERR_POLICY_MISSING`, `ERR_POLICY_EXPIRED`, `ERR_POLICY_STALE`), optional HMAC-SHA256 policy signature verification, and M5 structured policy-diff review (`ReviewChange`).
- `internal/ratelimit` (M3): Mutex-protected, atomically persisted fixed-window shared rate limiter enforcing both `per_account` (`broker + account_ref_id`) and `cross_broker_entity` (`investor_entity_id`) limits across shared `place`, `modify`, and `cancel` actions. All-or-nothing reservation guarantees no partial quota burn on denial or registration-threshold rejection.
- `internal/killswitch` (M3): Durable kill-switch state supporting global, per-broker, per-account (hashed), and per-algo halts across all modes (`fixture`, `paper`, `sandbox`, `live_read_only`).
- `internal/sandbox` (M4): Non-live enforcement boundary. Blocks `live_read_only` writes (`ERR_WRITE_BLOCKED_IN_MODE`), refuses unsupported broker sandboxes (`ERR_SANDBOX_UNSUPPORTED` for Zerodha/Groww/Dhan), enforces strict host allowlist (`api-sandbox.upstox.com`) for opt-in Upstox sandbox HTTP dispatch, and never blindly retries ambiguous order writes.
- `internal/audit` (M4): Append-only JSONL hash-chained decision log (`prev_hash` -> `SHA-256(record)` -> `record_hash`) synced to disk with startup and on-demand tamper detection (`ERR_AUDIT_INTEGRITY_FAILED`).
- `internal/metrics` & `internal/redact`: Zero-dependency Prometheus `/metrics` exposition with strict label hygiene (no account IDs or payloads) and secret/PAN/IP redaction.
- `internal/httpapi` & `cmd/compliance-engine`: Bounded HTTP service and offline CLI (`demo`, `report`, `serve`, `review-policy`, `verify-audit`).
- `migrations/001_init.sql`: Reference PostgreSQL DDL including `audit_records` immutability trigger for future multi-instance deployment.

## 3. Fail-Closed Design Invariants

1. **No live execution mode**: `domain.ParseMode` rejects anything other than `fixture`, `paper`, `sandbox`, or `live_read_only`.
2. **Unknown never equals true or zero**: `TriUnknown` for `static_ip_verified`, `daily_login_verified`, `instrument.active`, or `nil` for `auth.expires_at` always denies.
3. **Audit-or-deny**: If writing the immutable audit record fails, the decision verdict flips to `DENY` with `ERR_AUDIT_INTEGRITY_FAILED`.
4. **No cross-broker evasion**: Every evaluated order checks both `per_account` and `cross_broker_entity` budgets atomically before committing either counter.
