# Cross-Broker Portfolio Risk Engine — Implementation Plan

**Project:** 29/30  
**Repository:** `trading-india/cross-broker-portfolio-risk`  
**Status:** MVP vertical slice implemented and verified in fixture mode only (synthetic data, offline), 28 November 2026. No live, sandbox or paper integration exists; PostgreSQL persistence and the stretch goal are not implemented. Evidence: `make ci`, `reports/validation_report.md`, [README](README.md).  
**Target stack:** Python, NumPy, Polars, FastAPI, PostgreSQL  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

Consolidated own-account exposure, concentration, derivatives risk and hypothetical stress losses across brokers.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- [Indian Multi-Broker MCP Gateway](../multi-broker-mcp-gateway/plan.md)
- [NSE-BSE Instrument Master Service](../instrument-master-service/plan.md)
- [Indian Market Data Aggregator](../market-data-aggregator/plan.md)

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-Risk/portfolio-risk-analytics-engine](https://github.com/vaibhavkapur/Trading-Risk/tree/main/portfolio-risk-analytics-engine) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.
- [Trading-Risk/stress-testing-platform](https://github.com/vaibhavkapur/Trading-Risk/tree/main/stress-testing-platform) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
Read-only snapshots → identity/valuation → exposure aggregation → scenario risk → limits/report
```

### Key contracts
- `Position(account, instrument, qty, multiplier)`
- `Valuation`
- `RiskExposure`
- `StressScenario`
- `LimitBreach`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
cross-broker-portfolio-risk/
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

### M1 — Define consolidated account/position schema and distinguish holdings, pledged collateral and futures/options

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (`make demo` prints M1 to M5 in order for the baseline and the degraded scenario.)

### M2 — Map prices and multipliers with freshness and uncertainty rules

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (`make demo` prints M1 to M5 in order for the baseline and the degraded scenario.)

### M3 — Compute gross/net notional, sector concentration, delta exposure and deterministic shocks

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (`make demo` prints M1 to M5 in order for the baseline and the degraded scenario.)

### M4 — Add optional historical risk metrics with minimum data requirements

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (`make demo` prints M1 to M5 in order for the baseline and the degraded scenario.)

### M5 — Expose risk report with partial-account and stale-data warnings

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (`make demo` prints M1 to M5 in order for the baseline and the degraded scenario.)

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] Offsetting positions net only economically equivalent contracts — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py::test_scenario_1_*`)
- [x] Gross exposure retained separately — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py::test_scenario_2_*`)
- [x] Derivative multiplier correct — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py::test_scenario_3_*`)
- [x] Stale price flagged — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py::test_scenario_4_*`)
- [x] Missing broker makes aggregate partial — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py::test_scenario_5_*`)
- [x] Shock results match fixtures — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py::test_scenario_6_*`)

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions. (`tests/unit`, 131 tests)
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures. (`tests/contract`, 124 tests, including the pinned Trading-Risk pricer)
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable. (`tests/integration`, 70 tests; `tests/scenarios`, 53 tests)
- [x] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required. (Run locally and offline with `make ci`: ruff, mypy, bandit, lock and `pip check`, secret scan. No hosted CI pipeline exists because this directory is not a git repository. The separate, networked `make audit` reports open advisories that need Python 3.10 or later to fix; see `docs/runbook.md`.)
- [x] Record performance or numerical accuracy evidence using a documented workload, seed, baseline, environment and units appropriate to this project. Set targets from observed fixture results; do not invent production SLAs. (Accuracy: `fixtures/expected/*.json` and `tests/scenarios/test_expected_results.py`. Timing observations: `scripts/benchmark.py`, written to `reports/benchmark.json`. No targets were set.)
- [x] Reproduce the demo from a clean checkout; `make report` exports machine-readable results and assumptions, not just a success banner. (Reproduced from a fresh copy of the tree without the environment or generated files: `make setup`, `make ci`, `make demo`; the reports were byte-identical to `examples/`. A copy stood in for a checkout because there is no repository.)

## 6. Observability and operational behavior

- Instrument request/job counts, success and failure categories, processing duration, source freshness/coverage and any project-specific correctness failures. Use correlation IDs without account identifiers or private payloads.
- Provide health or job-status output, structured redacted logs, and diagnostics sufficient to explain incomplete results. Use bounded queues, deadlines and cancellation where relevant. Fail closed for invalid credentials, unclear permissions or unsafe write requests.
- Document setup, mode configuration, local reset, common failure diagnosis, data deletion and recovery procedures. CI must use mocks; opt-in broker checks must enforce documented rates and host allowlists.

## 7. Demo and deliverables

- [x] A local example that demonstrates the stated outcome on generated Indian-market fixtures, plus at least one project-specific failure scenario. (`make demo`: `baseline`, then `degraded` with a missing broker and a stale price)
- [x] Public README with a quickstart, diagram, supported features, scope limits and distinction between implemented vs planned functionality.
- [x] Example request/result or report with exact values explained by fixtures; use a dashboard only when it advances the project. (`examples/`)
- [x] Versioned configuration, automated verification commands and a redacted validation report. If broker tests were not performed, clearly label them unverified. (`config/*.v1.json`, `make ci`, `reports/validation_report.md`. Broker tests were not performed and are labelled unverified.)

## 8. Stretch goal (after MVP acceptance)

Add factor exposure and margin stress with assumptions and separate account-level constraints.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.
