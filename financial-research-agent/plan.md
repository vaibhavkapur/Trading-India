# Indian Financial Research Agent — Implementation Plan

**Project:** 10/30  
**Repository:** `trading-india/financial-research-agent`  
**Status:** Fixture-mode MVP implemented and verified offline on 28 November 2026 (see [README](README.md)). No live integration exists. Boxes below are checked only where the item was verified; unchecked items carry a note.  
**Target stack:** Python, FastAPI, PostgreSQL/pgvector, document parsers (implemented: Python, FastAPI, SQLite behind a storage port; PostgreSQL/pgvector is not implemented)  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

Source-grounded company research across NSE/BSE filings and authorized public company reports.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- [NSE-BSE Instrument Master Service](../instrument-master-service/plan.md)

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-Agentic/financial-research-agent](https://github.com/vaibhavkapur/Trading-Agentic/tree/main/financial-research-agent) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.
- [Trading-Agentic/financial-intelligence-rag-platform](https://github.com/vaibhavkapur/Trading-Agentic/tree/main/financial-intelligence-rag-platform) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
Source registry → ingestion → document provenance → hybrid search → evidence extractor → cited report
```

### Key contracts
- `Document(source_url, published_at, period_end, hash)`
- `FinancialFact(unit, basis, period)`
- `ResearchClaim(evidence_ids)`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
financial-research-agent/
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

> Implementation note (28 November 2026): the five milestones were delivered together as one change, not as five separately reviewed changes. Each is demonstrated by `make demo` and graded by `make report`; there is no per-milestone baseline comparison.

### M1 — Create allowlisted source registry and point-in-time ingestion for public/authorized filings

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (Demonstrated by `make demo`; see the note above on baselines.)

### M2 — Parse financial tables with standalone vs consolidated and INR unit normalization

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (Demonstrated by `make demo`; see the note above on baselines.)

### M3 — Build hybrid search and citation-bound structured extraction

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (Demonstrated by `make demo`; see the note above on baselines.)

### M4 — Generate company research brief with contradiction and missing-data flags

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (Demonstrated by `make demo`; see the note above on baselines.)

### M5 — Create golden extraction and citation evaluation corpus

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline. (Demonstrated by `make demo`; see the note above on baselines.)

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] Every numeric claim cites evidence — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py`; `reports/validation_report.json`)
- [x] Lakh/crore conversion exact — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py`; `reports/validation_report.json`)
- [x] No future filing in historical report — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py`; `reports/validation_report.json`)
- [x] Restatement preserves prior version — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py`; `reports/validation_report.json`)
- [x] Inaccessible document is flagged rather than hallucinated — prove with an automated assertion or reproducible report. (`tests/scenarios/test_required_scenarios.py`; `reports/validation_report.json`)

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions.
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures.
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable.
- [ ] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required.
  - Not checked off. `make ci` runs lint, formatting, the secret and real-data scan and the dependency pin check offline, and passes locally. Two parts are open: the GitHub workflow has never been executed, and the dependency vulnerability audit (`make audit`, needs network) fails with eight advisories that have no fix installable on Python 3.9. See `docs/assumptions.md#known-issues`.
- [x] Record performance or numerical accuracy evidence using a documented workload, seed, baseline, environment and units appropriate to this project. Set targets from observed fixture results; do not invent production SLAs.
- [x] Reproduce the demo from a clean checkout; `make report` exports machine-readable results and assumptions, not just a success banner. (Reproduced from a clean copy of the project directory with a fresh virtual environment; the workspace is not a git repository.)

## 6. Observability and operational behavior

- Instrument request/job counts, success and failure categories, processing duration, source freshness/coverage and any project-specific correctness failures. Use correlation IDs without account identifiers or private payloads.
- Provide health or job-status output, structured redacted logs, and diagnostics sufficient to explain incomplete results. Use bounded queues, deadlines and cancellation where relevant. Fail closed for invalid credentials, unclear permissions or unsafe write requests.
- Document setup, mode configuration, local reset, common failure diagnosis, data deletion and recovery procedures. CI must use mocks; opt-in broker checks must enforce documented rates and host allowlists.

## 7. Demo and deliverables

- [x] A local example that demonstrates the stated outcome on generated Indian-market fixtures, plus at least one project-specific failure scenario.
- [x] Public README with a quickstart, diagram, supported features, scope limits and distinction between implemented vs planned functionality.
- [x] Example request/result or report with exact values explained by fixtures; use a dashboard only when it advances the project.
- [x] Versioned configuration, automated verification commands and a redacted validation report. If broker tests were not performed, clearly label them unverified. (No broker tests were performed; labelled in the report's `not_verified` list.)

## 8. Stretch goal (after MVP acceptance)

Add earnings transcript extraction only where licensed and cross-company financial comparisons.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.
