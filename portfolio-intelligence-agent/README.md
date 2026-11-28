# Indian Portfolio Intelligence Agent

**Project:** 11/30 · `trading-india/portfolio-intelligence-agent`  
**Status:** MVP implemented in offline `fixture` mode (M1–M5 verified; live broker APIs intentionally **UNVERIFIED** until explicitly consented and configured).

A strictly **read-only** consolidated explanation of exposure, cross-account holdings overlap, exact P&L (where cost basis is known), and portfolio risk across four synthetic Indian brokerage accounts (`zerodha`, `groww`, `upstox`, `dhan`).

## Architecture

```mermaid
flowchart LR
    S["Authorized Account Snapshots\n(Zerodha / Groww / Upstox / Dhan)"] --> N["M1 Normalization\n(Free vs Pledged vs F&O vs Cash)"]
    N --> C["M2 ISIN Consolidation\n(ISO 6166 Luhn + Dedup + Lineage)"]
    I["NSE/BSE Instrument Master"] --> C
    C --> A["M3 Deterministic Analytics\n(Exact Decimal + Polars + Valuation)"]
    Q["Market Quotes\n(as_of + confidence)"] --> A
    A --> E["M4 Evidence-Bound Explanation\n(Claims + EvidenceFacts + Grounding Verifier)"]
    E --> O["FastAPI / CLI / Local UI /\nRedacted Validation Report"]
```

## Quickstart (Offline, Clean Checkout)

```bash
cd portfolio-intelligence-agent
make setup
make demo
make check   # runs lint, unit/contract/integration/scenario tests, security/secret scans, report & evaluation
```

Start the local FastAPI service and interactive read-only explorer at `http://127.0.0.1:8011`:

```bash
make serve
```

## Implemented vs Planned Scope

| Capability | Status | Notes |
|---|---|---|
| M1 — Snapshot normalization (Free, Pledged, Open F&O, Cash) | **Implemented** | Strict Pydantic v2 + exact `Decimal` INR + UTC/IST timestamps |
| M2 — ISIN merging with ISO 6166 check digit, dedup & lineage | **Implemented** | Merges NSE/BSE across brokers; deduplicates same-account duplicate IDs & mirrors |
| M3 — Concentration, overlap, allocation, P&L & valuation | **Implemented** | Missing cost basis stays `None` (never coerced to 0); Polars sector cross-check |
| M4 — Evidence-bound explanation & grounding verifier | **Implemented** | Zero-hallucination deterministic engine + fail-closed grounding & advice filter |
| M5 — Privacy-preserving synthetic demo, UI & evaluation | **Implemented** | 4 synthetic scenarios, FastAPI + static UI, CLI, evaluation & redacted report |
| Stretch — Hypothetical equity shock & local report export | **Implemented** | `POST /api/v1/portfolio/shock` and `portfolio-intel shock` |
| Sibling contract adapters (`cbpr`, `multi-broker-mcp-gateway`) | **Implemented** | Verified in `tests/contract/` |
| Live broker API integration (`live_read_only`) | **Planned / Unverified** | Fail-closed `ReadOnlyTransportGuard` implemented; live broker calls not run in CI |
| Pluggable remote LLM backend for narrative styling | **Planned** | `ExplanationProvider` protocol + `verify_explanation_grounding` gate ready |

## Verification & Required Scenarios

All five project-specific scenarios are proven by automated assertions (`tests/scenarios/test_required_scenarios.py`) and exported in machine-readable form via `make report`:

1. **Duplicate holding identifiers do not double count** (`scenario=duplicate_ids`)
2. **Missing cost basis cannot become zero** (`scenario=missing_cost_basis`)
3. **Cash and pledged holdings distinguished** (`scenario=baseline`)
4. **Exposure matches hand-calculated fixtures** (`fixtures/expected/baseline.json`)
5. **Unavailable broker marked partial** (`scenario=unavailable_broker`)

## Scope Limits & Safety Guarantees

- **Strictly read-only:** Write/order/funds-transfer operations fail closed with `WRITE_OPERATION_DENIED` (`HTTP 403`) at both configuration and transport boundaries.
- **No investment advice:** Explanations are strictly descriptive, evidence-bound, and checked against prohibited advice patterns.
- **No real credentials or accounts:** All fixtures use synthetic aliases (`zr-demo`, `gr-demo`, `ux-demo`, `dh-demo`) and synthetic ISO 6166 check-digit ISINs (`INE901SYN016`, etc.).
- **Documentation:** See [architecture.md](docs/architecture.md), [runbook.md](docs/runbook.md), and [assumptions.md](docs/assumptions.md).
