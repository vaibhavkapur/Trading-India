# Indian Market Intelligence Agent — Implementation Plan

**Project:** 13/30  
**Repository:** `trading-india/market-intelligence-agent`  
**Status:** Implemented and verified locally in fixture mode on 28 November 2026. The five milestones and the watchlist/evaluation stretch goal are complete. See the [quickstart](README.md), [sample brief](examples/daily-brief.txt) and [validation results](examples/validation.json).  
**Target stack:** Python, RSS/API ingestion, PostgreSQL, structured LLM, scheduler  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

A sourced daily briefing covering Indian market context, earnings, RBI releases and economic announcements.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- [Indian Financial Research Agent](../financial-research-agent/plan.md)

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-Agentic/macro-intelligence-agent](https://github.com/vaibhavkapur/Trading-Agentic/tree/main/macro-intelligence-agent) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.
- [Trading-Agentic/financial-sentiment-analysis-engine](https://github.com/vaibhavkapur/Trading-Agentic/tree/main/financial-sentiment-analysis-engine) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
Source ingest → deduplication → time-aware event store → fact extraction → cited digest
```

### Key contracts
- `MarketEvent(source, event_time, published_at, tags)`
- `DigestClaim`
- `CalendarEntry`
- `CoverageReport`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
market-intelligence-agent/
  plan.md
  README.md
  docs/
    architecture.md
    runbook.md
    assumptions.md
  src/
    domain/
    adapters/
    services/
  tests/
    unit/
    contract/
    integration/
    scenarios/
  fixtures/             # synthetic only
  examples/
  scripts/
  .env.example          # names/defaults only, never real keys
  Makefile
```

Adapt `src/` to idiomatic language conventions (e.g. Go `internal/`, Rust crates) rather than creating empty folders solely to match this example.

## 4. Implementation milestones

Each milestone should be a reviewable change with automated tests, assumptions recorded and a reproducible demonstration. Check off only after verification.

### M1 — Register authorized sources including RBI, exchange disclosures and company releases

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M2 — Normalize IST publication/event times and deduplicate syndicated reports

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M3 — Classify macro, sector, earnings and corporate actions with confidence

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M4 — Generate concise dated digest from retrieved evidence with fact/opinion separation

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M5 — Build offline replay and scheduling with idempotent daily run keys

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] Duplicate story appears once — prove with an automated assertion or reproducible report.
- [x] Future releases excluded from as-of brief — prove with an automated assertion or reproducible report.
- [x] Rumor labeled unverified — prove with an automated assertion or reproducible report.
- [x] Missing feed makes coverage warning — prove with an automated assertion or reproducible report.
- [x] Each headline has source and date — prove with an automated assertion or reproducible report.

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions.
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures.
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable.
- [x] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required.
- [x] Record performance or numerical accuracy evidence using a documented workload, seed, baseline, environment and units appropriate to this project. Set targets from observed fixture results; do not invent production SLAs.
- [x] Reproduce the demo from a clean checkout; `make report` exports machine-readable results and assumptions, not just a success banner.

## 6. Observability and operational behavior

- Instrument request/job counts, success and failure categories, processing duration, source freshness/coverage and any project-specific correctness failures. Use correlation IDs without account identifiers or private payloads.
- Provide health or job-status output, structured redacted logs, and diagnostics sufficient to explain incomplete results. Use bounded queues, deadlines and cancellation where relevant. Fail closed for invalid credentials, unclear permissions or unsafe write requests.
- Document setup, mode configuration, local reset, common failure diagnosis, data deletion and recovery procedures. CI must use mocks; opt-in broker checks must enforce documented rates and host allowlists.

## 7. Demo and deliverables

- [x] A local example that demonstrates the stated outcome on generated Indian-market fixtures, plus at least one project-specific failure scenario.
- [x] Public README with a quickstart, diagram, supported features, scope limits and distinction between implemented vs planned functionality.
- [x] Example request/result or report with exact values explained by fixtures; use a dashboard only when it advances the project.
- [x] Versioned configuration, automated verification commands and a redacted validation report. If broker tests were not performed, clearly label them unverified.

## 8. Stretch goal (after MVP acceptance)

Add watchlist-specific briefing and evaluation for factuality, novelty and timeliness.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.
