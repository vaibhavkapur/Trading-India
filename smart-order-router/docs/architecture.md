# Indian Smart Order Router — Architecture (`sor.v1`)

## Overview

The Indian Smart Order Router evaluates eligible brokerage accounts and Indian equity/F&O venues (NSE, BSE) and produces deterministic, explainable route proposals without promising best execution.

```text
RouteRequest (sor.v1)
  │
  ▼
[1] Validation Boundary (internal/domain/validate.go)
    - Schema version, UTC timestamp, execution mode allowlist (no live mode)
    - Instrument lot size, tick size paise alignment, non-negative weights summing to 10000 bps
  │
  ▼
[2] M1 Eligibility & Capability Gate (internal/eligibility/eligibility.go)
    - Account ACTIVE, verified entitlement, static IP configured
    - Per-broker execution mode, segment (EQ_CASH/FO_OPT/FO_FUT), venue (NSE/BSE), product (CNC/MIS/NRML), order type
    - Unknown (null) margin fails closed (ERR_UNKNOWN_VALUE; never coerced to 0)
    - Dual rate-limit guard: per-account window AND global cross-broker entity window (prevents rate-limit evasion)
  │
  ▼
[3] M2 Synchronized Quote, Health & Fee Joiner (internal/market/joiner.go, internal/fees/calculator.go)
    - Rejects missing quotes, null/crossed prices, future skew (>250ms), stale quotes (age > max_quote_age_ms)
    - Resolves effective-dated versioned fee schedules (exact fixed-point paise arithmetic via math/big)
    - Rejects unavailable/degraded-below-threshold/unknown broker health telemetry
    - Verifies available margin >= estimated required margin + total statutory & brokerage charges
  │
  ▼
[4] M3 Deterministic Constrained Scoring & Sensitivity (internal/scoring/scorer.go, internal/router/router.go)
    - Exact integer scoring (0..100000 scale, zero floating-point drift):
      CostScore, SpreadScore, LatencyScore, MarginScore, HealthScore
    - Permutation-invariant total tie-break order:
      (TotalScore DESC, AllInCost ASC, QuoteAgeMs ASC, P95LatencyMs ASC, Broker ASC, Venue ASC, AccountAlias ASC)
    - 5-scenario sensitivity analysis (cost/health/latency weight shifts, primary fee shock, primary health degradation)
  │
  ▼
[5] M5 Explainable RouteDecision → Paper Gateway & Durable Journal (internal/gateway/paper.go, internal/store/journal.go)
    - Emits structured rationale, explicit fallback policy, and disclaimer
    - Paper gateway enforces read-only guards, idempotency by client_order_id, and bounded pre-submit fallback
    - Strict Ambiguous-Ack Guard: timeout/ambiguous ack locks client_order_id in UNKNOWN_PENDING_RECONCILIATION
      in the durable append-only journal and blocks any cross-broker retry until explicitly reconciled
```

## Package Layout

| Path | Responsibility | Network Access |
|---|---|---|
| `internal/domain` | Versioned data contracts (`sor.v1`), error taxonomy, exact fixed-point INR/paise math, boundary validation | None |
| `internal/eligibility` | M1 account/venue/segment capability checks, margin formulas, per-account & cross-broker rate-limit enforcement | None |
| `internal/fees` | Effective-dated Indian brokerage + statutory tax (STT, exchange txn, SEBI, stamp duty, GST, DP) calculator | None |
| `internal/market` | M2 synchronized quote freshness, health, fee, and margin joiner | None |
| `internal/scoring` | M3 fixed-point multi-factor scorer and total deterministic tie-breaker | None |
| `internal/router` | Routing engine, rationale builder, fallback policy, and 5-scenario sensitivity analyzer | None |
| `internal/replay` | M4 deterministic synthetic corpus replay comparing `smart_router_balanced` against 4 baselines | None |
| `internal/gateway` | M5 paper execution simulator with idempotency, read-only guard, and ambiguous-ack no-reroute lock | None |
| `internal/store` | Durable append-only JSONL journal with restart recovery (plus PostgreSQL DDL in `db/migrations/001_init.sql`) | None |
| `internal/observability` | Prometheus text exposition metrics and sensitive-field redacting structured JSON logger | None |
| `internal/adapters/fixture` | Offline synthetic fixture reader with schema-version and `synthetic=true` enforcement | None |
| `internal/api` | HTTP server exposing `/healthz`, `/metrics`, `/v1/route`, `/v1/execute` with bounded deadlines | Local loopback (`127.0.0.1`) |
| `cmd/sor` | CLI entrypoint (`demo`, `replay`, `report`, `serve`) | Only in `serve` |

## Contract Guarantees

1. **No Live Execution Mode**: `TRADING_MODE` only permits `fixture` (default), `paper`, `sandbox`, and `live_read_only`. Any `live` or unrecognized mode is rejected at the boundary with `ERR_UNSUPPORTED_MODE`.
2. **Exact Monetary Arithmetic**: All prices, notional values, margins, and fees are stored in `int64` Indian paise (`1 INR = 100 paise`) with arbitrary-precision `big.Int` half-up rounding in `domain.MulDivRound`.
3. **Unknown Value Preservation**: Nullable pointers (`*int64`) represent unknown margin, quote prices, quantities, and broker telemetry. Missing values fail closed with `ERR_UNKNOWN_VALUE` instead of silently coercing to zero.
4. **UTC Persistence / IST Presentation**: All stored timestamps are RFC3339 UTC; decision and execution outputs also surface `Asia/Kolkata` (`+05:30`) fields (`decided_at_ist`, `generated_at_ist`).
5. **Redaction by Construction**: Account identifiers (`account_id`), tokens, keys, and passwords are never exported in Prometheus metrics, route decisions (which only expose redacted `account_alias`), or structured JSON logs.
