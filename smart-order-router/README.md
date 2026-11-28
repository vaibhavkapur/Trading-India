# Indian Smart Order Router (`trading-india/smart-order-router`)

**Project:** 02/30 · **Schema:** `sor.v1` · **Default Mode:** `TRADING_MODE=fixture`  
**Stack:** Go (zero external dependencies), PostgreSQL DDL (`db/migrations/001_init.sql`), Prometheus exposition (`/metrics`)

Explainable, deterministic broker and venue selection for eligible Indian equity and index option orders using quote freshness, exact fixed-point costs/taxes, available margin, broker reliability, and regulatory rate-limit boundaries — **without promising best execution**.

> **Safety & Verification Notice:** This MVP runs 100% offline against synthetic Indian-market fixtures (`fixtures/`) and an in-process paper gateway. **Live broker integration tests are UNVERIFIED.** No real brokerage accounts, credentials, live market feeds, or live order execution endpoints are accessed or supported.

---

## Architecture

```text
RouteRequest (sor.v1)
  │
  ▼
[Validation] ──▶ [M1 Eligibility & Dual Rate Limits] ──▶ [M2 Quote + Health + Fee Joiner]
                                                                      │
                                                                      ▼
[M5 Paper Gateway & Durable Journal] ◀── [M5 Rationale & Fallback] ◀── [M3 Constrained Scoring & Sensitivity]
        │
        ├── Clean PRE_SUBMIT_REJECT ──▶ Bounded fallback to runner-up
        └── AMBIGUOUS_ACK / Timeout ──▶ LOCK in UNKNOWN_PENDING_RECONCILIATION (NEVER reroute across brokers)
```

See [docs/architecture.md](docs/architecture.md), [docs/runbook.md](docs/runbook.md), and [docs/assumptions.md](docs/assumptions.md).

---

## Quickstart

```bash
cd smart-order-router

make setup             # Build offline Go binary (.cache/sor) with GOPROXY=off
make demo              # Run synthetic routing demo, failure scenarios, and corpus replay
make test              # Run unit and contract tests
make integration-test  # Run restart-recovery, HTTP/Prometheus, and required scenario tests
make report            # Generate machine-readable validation report -> out/validation.json
make ci                # Run full offline CI: setup, lint, security, test, integration-test, report
```

To launch the local loopback HTTP service (`GET /healthz`, `GET /metrics`, `POST /v1/route`, `POST /v1/execute`):

```bash
TRADING_MODE=paper ./.cache/sor serve
```

---

## Example Output (Explained by Fixtures)

For `BUY 50 RELIANCE` (`EQ_CASH`, `CNC`, limit ₹1,285.00, evaluated at `2026-11-28T03:45:00Z` / `09:15:00 IST`) from [examples/sample_route_request.json](examples/sample_route_request.json):

- **Winner:** `dhan` (`dhn-main`) on `NSE` — Score **`97120/100000`** (`cost=100000`, `spread=96000`, `latency=87600`, `margin=100000`, `health=98900`)
- **Reference Price & Fees:** ₹1,284.75 ask, estimated statutory + brokerage charges **₹76.20** (`fee-dhn-nse-eq-cnc-2026` v2026.10.1), 2 bps spread, 240ms quote age, 62ms p95 latency
- **Runner-Up:** `zerodha` (`zrd-main`) on `NSE` — Score **`96099/100000`** (+1,021 pt margin due to tighter Dhan ask ₹1,284.75 vs ₹1,284.80 and 62ms vs 88ms p95 latency)
- **Sensitivity:** Increasing Dhan fees by +50% + ₹20.00 or degrading Dhan health flips the top route to **`zerodha/NSE`**
- **Excluded:** `groww/BSE` excluded with `ERR_MISSING_CAPABILITY` (`groww` fixture only supports `NSE`/`EQ_CASH`/`LIMIT`)

### M4 Synthetic Corpus Replay (`seed=20261128`, 8 orders)

| Strategy | Routed | No Route | Total Fees | Avg Spread | Avg P95 | Avg Health |
|---|---:|---:|---:|---:|---:|---:|
| `smart_router_balanced` | 7 | 1 | ₹909.93 | 3 bps | 69 ms | 9901 bps |
| `baseline_fixed_zerodha` | 6 | 2 | ₹533.00 | 5 bps | 88 ms | 9940 bps |
| `baseline_fixed_upstox` | 7 | 1 | ₹960.89 | 4 bps | 74 ms | 9910 bps |
| `baseline_lowest_cost_only` | 7 | 1 | ₹886.92 | 3 bps | 75 ms | 9913 bps |
| `baseline_lowest_latency_only` | 7 | 1 | ₹886.34 | 3 bps | 64 ms | 9893 bps |

Note: `baseline_fixed_zerodha` fails closed on `req-corpus-007` (`BUY 160 HDFCBANK CNC`, ~₹2.78L notional > Zerodha's ₹2.50L synthetic margin) while `smart_router_balanced` routes it to Upstox (₹3.00L margin). All strategies reject `req-corpus-008` (`STALECO`, 15s quote age > 2s limit). See [examples/sample_validation_report.json](examples/sample_validation_report.json).

---

## Implemented vs Planned Scope

### Implemented (MVP M1–M5)
- **M1:** Account, venue, segment (`EQ_CASH`, `FO_OPT`, `FO_FUT`), product, order-type, execution-mode, entitlement, static-IP, and dual rate-limit (per-account + cross-broker entity cap) eligibility gates.
- **M2:** Synchronized quote freshness/validity validation, effective-dated Indian fee & statutory tax calculator in exact integer paise, broker health gating, and strict unknown-value rejection (`ERR_UNKNOWN_VALUE`).
- **M3:** Deterministic fixed-point 5-factor scoring (`0..100000`), permutation-invariant total tie-break ordering, and 5-scenario sensitivity analysis.
- **M4:** Deterministic seeded corpus replay comparing the smart router against 4 routing baselines.
- **M5:** Structured rationale, fallback policy, paper gateway with idempotency and persistent ambiguous-ack no-reroute guard (`FileJournalStore` restart recovery), PostgreSQL migration DDL, Prometheus `/metrics`, redacted structured logs, HTTP API, offline security/secret audit (`scripts/audit.py`), and `make report`.

### Planned / Out of Scope for MVP
- Live PostgreSQL driver wiring (schema ready in `db/migrations/001_init.sql`; MVP uses zero-dependency durable JSONL).
- Opt-in authenticated read-only or Upstox sandbox HTTP adapters (requires verified broker entitlements and separate compliance review).
- Stretch goal: Comparing execution quality against a fixed-broker baseline using licensed historical observations.
- Live real-capital execution (explicitly excluded by the repository engineering contract).
