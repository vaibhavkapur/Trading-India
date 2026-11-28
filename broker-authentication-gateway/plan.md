# Broker Authentication Gateway — Implementation Plan

**Project:** 05/30  
**Repository:** `trading-india/broker-authentication-gateway`  
**Status:** MVP implemented and verified offline against a synthetic broker (28 November 2026). No live or sandbox broker integration has been run; see [docs/assumptions.md](docs/assumptions.md) and [reports/validation-report.md](reports/validation-report.md).  
**Target stack:** Go, local encrypted vault or OS keychain, OAuth callback, PostgreSQL  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

Secure broker-specific authorization and capability discovery for the user's own accounts, with session expiry and revocation.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- No prerequisite project. Publish stable contracts for downstream projects.

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-Software/projects/17-multi-broker-trading-gateway](https://github.com/vaibhavkapur/Trading-Software/tree/main/projects/17-multi-broker-trading-gateway) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
User consent → broker auth flow → backend callback → secret vault → scoped token handle → adapter
```

### Key contracts
- `BrokerAccountRef`
- `TokenMetadata(expires_at, scopes, mode)`
- `AuthSession(state, nonce)`
- `CapabilitySnapshot`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
broker-authentication-gateway/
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

> Verification note (28 November 2026): the boxes below are ticked on the strength of offline tests and the `make demo` run against the synthetic fixture broker. None of them means a connector was run against its real broker.

### M1 — Document each broker's approved authorization flow and subscription prerequisites

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M2 — Implement per-broker connector with user-driven login, callback validation and secure secret store

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M3 — Model expiry, revocation and reauthorization without automating OTP or password entry

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M4 — Implement read-only capability checks and static-IP configuration evidence without changing live settings automatically

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M5 — Expose health and redacted audit metadata

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] Invalid OAuth state rejected — prove with an automated assertion or reproducible report.
- [x] Expired token blocks calls — prove with an automated assertion or reproducible report.
- [x] Tokens never appear in logs or Git — prove with an automated assertion or reproducible report.
  - The workspace is not a Git repository yet, so the Git half is proved by scanning the working tree and checking that `.gitignore` covers runtime data, not by scanning history.
- [x] Sandbox token cannot authenticate live requests — prove with an automated assertion or reproducible report.
- [x] Revocation disables dependent access — prove with an automated assertion or reproducible report.

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions.
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures.
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable.
- [ ] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required.
  - Partly met, so left open. `make lint` ran offline and passed formatting, `go vet`, module verification, the no-third-party-dependency check and the project secret scan. `govulncheck`, `staticcheck`, `golangci-lint` and `gitleaks` were not installed and are reported as skipped, and the CI workflow has not been executed on GitHub.
- [x] Record performance or numerical accuracy evidence using a documented workload, seed, baseline, environment and units appropriate to this project. Set targets from observed fixture results; do not invent production SLAs.
  - Evidence is in the report's performance section. It is a first measurement: there is no baseline to compare with and no target has been set from it yet.
- [x] Reproduce the demo from a clean checkout; `make report` exports machine-readable results and assumptions, not just a success banner.
  - Checked with a fresh copy of the tree, an empty environment and a cold build cache (there is no Git checkout to clone).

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

Add OS keychain integration and permission-review dashboard; never share credentials across accounts.

Not started.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.
