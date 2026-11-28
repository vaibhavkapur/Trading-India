# SEBI Retail Algo Compliance Engine

> **Prototype Disclaimer:** Policy-as-code prototype modeling Indian retail algorithmic trading controls (SEBI, NSE/BSE, and Zerodha/Upstox/Groww/Dhan ecosystems). **Not** regulatory certification, legal advice, or a live trading system. No real brokerage accounts or live orders are supported.

## Architecture

```mermaid
flowchart LR
    Order["OrderContext Proposal"] --> Engine["Typed Compliance Engine"]
    Sources["M1 Source Register & Broker Capability Matrix"] --> Engine
    Policies["Effective-Dated PolicyVersion Store"] --> Engine
    BAG["Auth Adapter (BAG Fixture)"] --> Engine
    IMS["Instrument Adapter (IMS Fixture)"] --> Engine
    Engine --> Rate["M3 Atomic Shared Rate Gate (Per-Account + Cross-Broker)"]
    Engine --> KS["M3 Persistent Kill Switch"]
    Engine --> Sandbox["M4 Sandbox/Paper Dispatcher (Never Live)"]
    Engine --> Audit["M4 SHA-256 Hash-Chained Audit Log"]
    Engine --> Metrics["Prometheus /metrics & Redacted Logs"]
```

## Quickstart (100% Offline)

Requires Go 1.24+ and Python 3 (for offline secret/security scan). Zero external Go dependencies.

```bash
make setup
make lint
make test
make integration-test
make demo
make report
```

To run the local HTTP service on `127.0.0.1:8088`:

```bash
./bin/compliance-engine serve -fixtures ./fixtures -state ./.local-state
```

To run an M5 policy change review diff between v1 and candidate v2:

```bash
./bin/compliance-engine review-policy \
  -base ./fixtures/policies/sebi-retail-algo-v1.json \
  -candidate ./fixtures/policies/sebi-retail-algo-v2-candidate.json
```

## Implemented vs Planned Scope

### Implemented (MVP Milestones M1–M5)
- **M1 Source Register & Broker Capability Matrix:** Effective-dated SEBI/NSE/BSE/broker references and dated capability matrix for Zerodha, Upstox, Groww, and Dhan (`fixtures/sources/register.json`).
- **M2 Typed Policy Engine:** Eligibility checks for exchange/segment/order-type/derivative universe, BAG-compatible auth & daily login verification, static IP verification & registration match, algo tag & registration evidence, IMS-compatible instrument active/tick/lot validation, exact fixed-point INR (`Paise`) notional ceiling, input staleness, and `Asia/Kolkata` session window rules.
- **M3 Atomic Shared Rate Gate & Kill Switch:** Concurrency-safe, restart-persistent per-account and cross-broker (`investor_entity_id`) rate windows shared across `place`/`modify`/`cancel`; fail-closed handling for missing, expired, or stale policies; persistent kill switch blocking `fixture`, `paper`, and `sandbox` writes.
- **M4 Sandbox-Only Enforcement & Immutable Audit Log:** Offline mock + host-allowlisted opt-in HTTP adapter for Upstox sandbox (`api-sandbox.upstox.com`, zero blind write retries), explicit `ERR_SANDBOX_UNSUPPORTED` for Zerodha/Groww/Dhan, write block in `live_read_only`, and SHA-256 hash-chained append-only audit log with tamper detection.
- **M5 Policy Change Review & Boundary Suite:** Structured policy diff engine with severity classification (`low`/`medium`/`high`) and compliance signoff flagging, optional HMAC-SHA256 policy signature verification, Prometheus `/metrics`, redacted logs, unit/contract/integration/scenario suites, and machine-readable `make report`.

### Planned / Out of Scope
- Live production trading execution (explicitly excluded).
- Live network verification against broker APIs (all broker live/sandbox network tests are currently **unverified**; CI runs strictly offline).
- External PostgreSQL runtime driver integration (DDL provided in `migrations/001_init.sql`; local durable file-backed store used offline).
- Asymmetric HSM-backed signed policy releases and multi-reviewer approval workflow (stretch goal foundation implemented via HMAC signing helper).

## Documentation & Artifacts

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Source Register](docs/assumptions.md)
- [Example Evaluation & Fixture Breakdown](examples/expected-decision-summary.md)
- [PostgreSQL Schema](migrations/001_init.sql)
