# Agentic Trading Platform India — Implementation Plan

**Project:** 09/30  
**Repository:** `trading-india/agentic-trading-platform`  
**Status:** Fixture-mode MVP implemented and verified offline on 28 November 2026; see the [verification record](#10-verification-record). No broker, sandbox or live integration exists.  
**Target stack:** Python, FastAPI, structured LLM output, Go policy service, React  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

An auditable agent that researches Indian instruments, proposes a paper order and executes only after deterministic validation and human approval.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- [Indian Multi-Broker MCP Gateway](../multi-broker-mcp-gateway/plan.md)
- [Indian Multi-Broker Trading Gateway](../multi-broker-trading-gateway/plan.md)
- [SEBI Retail Algo Compliance Engine](../sebi-algo-compliance-engine/plan.md)
- [Cross-Broker Portfolio Risk Engine](../cross-broker-portfolio-risk/plan.md)

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-Software/projects/01-agentic-trading-platform](https://github.com/vaibhavkapur/Trading-Software/tree/main/projects/01-agentic-trading-platform) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.
- [Trading-Software/projects/15-agentic-trading-guardrails](https://github.com/vaibhavkapur/Trading-Software/tree/main/projects/15-agentic-trading-guardrails) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
User request → intent schema → read-only research → risk/cost checks → immutable proposal → approval → sandbox OMS
```

### Key contracts
- `TradeIntent`
- `ResearchEvidence`
- `OrderProposal(terms_hash, expires_at)`
- `PolicyDecision`
- `Approval`
- `PaperExecution`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
agentic-trading-platform/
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

### M1 — Adapt the existing planner to INR, Indian instruments and product/lot conventions

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M2 — Bind read-only tools and enforce structured output with no arbitrary execution

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M3 — Implement deterministic risk, compliance and freshness checks and one-use approval

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M4 — Connect only paper/supported sandbox execution and status tracking

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

### M5 — Build prompt-injection, stale data and approval replay evaluation suite

- [x] Implement the milestone in the core and relevant adapter(s).
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions.
- [x] Demonstrate the change using the preceding milestone as the baseline.

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] Ambiguous instrument requires clarification — prove with an automated assertion or reproducible report.
- [x] Model cannot call order APIs directly — prove with an automated assertion or reproducible report.
- [x] Changed price/quantity invalidates approval — prove with an automated assertion or reproducible report.
- [x] Stale quotes and risk failures block — prove with an automated assertion or reproducible report.
- [x] Duplicate approval cannot submit twice — prove with an automated assertion or reproducible report.
- [x] Audit reconstructs decision — prove with an automated assertion or reproducible report.

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions.
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures.
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable.
- [ ] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required.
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

Add multi-agent research committee with independent deterministic final gate, not autonomous live trading.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.

## 10. Verification record

Checked on 28 November 2026. Evidence is in `reports/` (regenerate with `make report` and `make mutation`); assumptions and limits are in [docs/assumptions.md](docs/assumptions.md).

**How the milestones were delivered.** M1 to M5 were built together, not as five separate changes, and this directory is not a git repository, so there is no per-milestone baseline to compare against. Each "demonstrate" box is ticked on the strength of the cumulative demo (`make demo`, 38 steps) and evaluation suite (`make eval`, 36 cases), which exercise every milestone's behaviour. M1 did not adapt the existing planner: that project has no licence, so the planner was written here independently.

| Item | Evidence |
| --- | --- |
| M1 INR, Indian instruments, product and lot conventions | `tests/unit/test_money_and_parsing.py`, `test_grounding_and_resolution.py`; Go `policy` tests; `examples/README.md` |
| M2 read-only tools, structured output, no arbitrary execution | `tests/unit/test_tools_and_transport.py`, `test_planners.py`; eval S2 and M5-INJECTION |
| M3 deterministic checks and one-use approval | Go `policy`, `approval` and `gate` tests; eval S3, S4, S5 |
| M4 paper execution and status tracking | Go `venue` and `gate` tests; `tests/integration`; demo |
| M5 evaluation suite | `reports/eval-report.json`: 36 of 36 cases |
| Six required scenarios | eval S1 to S6, `tests/scenarios`, `make demo` |
| Unit, contract, integration and scenario tests | `make test`, `make integration-test`: all pass |
| Performance evidence | `reports/perf-report.json`, with targets set from the observed baseline |
| Clean checkout and `make report` | Passed on a clean copy on the same machine; not tried elsewhere |
| Mutation check | `reports/mutation-report.json`: every removed control was caught by a test |

**Left unticked: lint, formatting, dependency/security scanning and secret scanning in offline CI.**

- Formatting, lint (including security lint rules), type checks and the secret scan run offline through `make lint` and `make ci`, and pass.
- No CI service is configured. There is no repository to attach one to.
- Dependency vulnerability scanning cannot run offline. Run by hand, it was clean for Python and npm and found six open advisories in the standard library of the installed Go 1.27.1 toolchain. They need Go 1.27.4 or later and are not fixed. See [dependency audits](docs/assumptions.md#dependency-audits).

**Not verified at all:** any broker, sandbox or live endpoint; the LLM planner against a real model; the session, holiday, fee and regulatory values, which are placeholders; integration with the four prerequisite projects.
