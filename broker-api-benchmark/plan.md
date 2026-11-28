# Broker API Performance Benchmark — Implementation Plan

**Project:** 03/30  
**Repository:** `trading-india/broker-api-benchmark`  
**Status:** MVP implemented and verified against synthetic fixtures only (28 November 2026). No request has been sent to any broker; live read-only mode exists but has never run, and Dhan's endpoints are unverified. See [README](README.md), [docs/assumptions.md](docs/assumptions.md) and [reports/validation-report.md](reports/validation-report.md).  
**Target stack:** Go or Rust, HDR Histogram, Prometheus, Grafana  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

A repeatable comparison of permitted read endpoint latency, websocket freshness and failure recovery across the four brokers.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- [Broker Authentication Gateway](../broker-authentication-gateway/plan.md)
- [NSE-BSE Instrument Master Service](../instrument-master-service/plan.md)

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-High-Frequency/projects/09-latency-performance-lab](https://github.com/vaibhavkapur/Trading-High-Frequency/tree/main/projects/09-latency-performance-lab) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
Probe scheduler → rate-limited broker clients → timestamp collector → histograms → comparison report
```

### Key contracts
- `ProbePlan(endpoint, rate, window)`
- `Sample(start_ns, end_ns, source_ts, status)`
- `RunMetadata`
- `PercentileSummary`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
broker-api-benchmark/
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

> Implementation note (28 November 2026): the five milestones were built and delivered together, not as five separately reviewed changes, and the workspace is not a git repository, so there is no per-milestone history. Each box below is checked on the evidence named beside it, which `make ci` reproduces offline. "Baseline" in the demonstrations is the `baseline` fixture run.

### M1 — Define equivalent read-only workloads, observation windows and clock-quality requirements

- [x] Implement the milestone in the core and relevant adapter(s). — `internal/domain`, `internal/config`, `internal/clock`, `internal/adapters/brokers` (capability matrix); `brokerbench validate|plan|capabilities`.
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `fixtures/runs/*.json`, `fixtures/contracts/*`; `internal/domain`, `internal/config`, `internal/clock` tests; check `invalid-inputs-rejected`.
- [x] Demonstrate the change using the preceding milestone as the baseline. — No preceding milestone: `make demo` baseline run; its report states the workload, windows, equivalence and clock quality.

### M2 — Instrument DNS/connect/TLS/HTTP where measurable and track quote age separately from RTT

- [x] Implement the milestone in the core and relevant adapter(s). — `internal/probe` (`httptrace` phases, quote age), simulated and loopback transports.
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `TestTracerPhases`, `TestProbeLeavesMissingSourceTimestampUnknown`, `TestPairedSlotsExactTimingsAndPhases`; scenario `missing-timestamps`.
- [x] Demonstrate the change using the preceding milestone as the baseline. — `delay-100ms` against `baseline` (`reports/demo/comparison-delay-100ms.md`); loopback check measures connect and TLS on real sockets. DNS is never exercised on a real lookup.

### M3 — Add controlled websocket reconnect and mock fault workloads

- [x] Implement the milestone in the core and relevant adapter(s). — `internal/engine/stream.go`, `internal/adapters/fixture` (fault scripts, tick feed). Fixture feed only: no broker websocket protocol is implemented.
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — Scenarios `faults`, `ws-reconnect`; `TestStreamReconnectAndRecovery`, `TestStreamOutageAtWindowEndIsUnrecoveredNotInvented`, `TestMockAnswersFaultsInEachBrokersOwnErrorShape`.
- [x] Demonstrate the change using the preceding milestone as the baseline. — `ws-reconnect` and `faults` runs against `baseline`; check `stream-recovery-measured`.

### M4 — Execute paired runs within documented rate budgets and store redacted summaries

- [x] Implement the milestone in the core and relevant adapter(s). — `internal/engine/rest.go` (paired slots), `internal/ratelimit`, `internal/store`.
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `TestMultipleBudgetsHoldUnderRandomDemand`, `TestPreflightRejectsScheduleBeyondBudget`, `internal/store` tests, stored-summary contract test.
- [x] Demonstrate the change using the preceding milestone as the baseline. — Checks `throttle-within-budget`, `stored-summary-is-redacted`, `rerun-is-byte-identical`; rate-budget table in every report.

### M5 — Generate p50/p95/p99, error rate, coverage and confidence caveats

- [x] Implement the milestone in the core and relevant adapter(s). — `internal/stats`, `internal/report`; `brokerbench report|compare`.
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `internal/stats` and `internal/report` tests, including empirical confidence-interval coverage and reliability thresholds.
- [x] Demonstrate the change using the preceding milestone as the baseline. — `reports/demo/*/report.md` and `summary.json`; check `equivalent-endpoints-and-sample-sizes`.

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] Synthetic 100 ms delay is detected within defined tolerance — prove with an automated assertion or reproducible report. Check `delay-100ms-detected` (simulated, tolerance 1 ms: p50 40.0 → 140 ms) and `loopback-delay-100ms-within-tolerance` (real TLS sockets, tolerance 25 ms); negative controls in `tests/scenarios`.
- [x] Throttling never exceeds configured limits — prove with an automated assertion or reproducible report. Check `throttle-within-budget`: the mock audits arrivals server-side against the documented budgets; `internal/ratelimit` property test.
- [x] Missing source timestamp is not fabricated — prove with an automated assertion or reproducible report. Check `missing-timestamp-not-fabricated`; `null` in `summary.json`, `n/a` in the report.
- [x] 429 and auth errors classified separately — prove with an automated assertion or reproducible report. Check `rate-limit-and-auth-classified-separately`; `TestClassifyHTTPKeepsRateLimitAndAuthApart`.
- [x] Report compares equivalent endpoints and records sample sizes — prove with an automated assertion or reproducible report. Check `equivalent-endpoints-and-sample-sizes`; quote ages of different kinds or resolutions are refused, not ranked.

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions. `make test` (race detector on).
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures. `tests/contract` with a golden file of contract shapes. The prerequisite projects' real schemas are not reconciled; the fixtures use this project's own minimal contract.
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable. `tests/scenarios`, `tests/integration` (`make integration-test`).
- [x] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required. `make ci` passes locally with `GOPROXY=off`. The GitHub workflow (`../.github/workflows/broker-api-benchmark.yml`) has never executed. The vulnerability-database lookup (`make vuln`) needs the network and is outside offline CI; it was clean on Go 1.27.4 on 28 November 2026.
- [x] Record performance or numerical accuracy evidence using a documented workload, seed, baseline, environment and units appropriate to this project. Set targets from observed fixture results; do not invent production SLAs. `reports/benchmarks.txt`, `reports/validation-report.json`, `docs/assumptions.md#performance-evidence`. One machine, single runs.
- [x] Reproduce the demo from a clean checkout; `make report` exports machine-readable results and assumptions, not just a success banner. `make setup && make ci` on a copy without build outputs reproduced the baseline `summary.json` byte for byte (the Go module cache was already populated; `make setup` needs the network once). `reports/*.json`.

## 6. Observability and operational behavior

- Instrument request/job counts, success and failure categories, processing duration, source freshness/coverage and any project-specific correctness failures. Use correlation IDs without account identifiers or private payloads.
- Provide health or job-status output, structured redacted logs, and diagnostics sufficient to explain incomplete results. Use bounded queues, deadlines and cancellation where relevant. Fail closed for invalid credentials, unclear permissions or unsafe write requests.
- Document setup, mode configuration, local reset, common failure diagnosis, data deletion and recovery procedures. CI must use mocks; opt-in broker checks must enforce documented rates and host allowlists.

## 7. Demo and deliverables

- [x] A local example that demonstrates the stated outcome on generated Indian-market fixtures, plus at least one project-specific failure scenario. `make demo`; `examples/quick-fixture-run.json`; failure scenarios `faults`, `missing-timestamps`, `ws-reconnect`.
- [x] Public README with a quickstart, diagram, supported features, scope limits and distinction between implemented vs planned functionality. `README.md`.
- [x] Example request/result or report with exact values explained by fixtures; use a dashboard only when it advances the project. `reports/demo/`, `examples/README.md`. A Grafana dashboard is provisioned under `deploy/` but the stack has never been started.
- [x] Versioned configuration, automated verification commands and a redacted validation report. If broker tests were not performed, clearly label them unverified. `run_config/v1`, `brokerbench verify`, `reports/validation-report.md`. **Broker tests were not performed: live behaviour of all four brokers is unverified.**

## 8. Stretch goal (after MVP acceptance)

Add repeatable geographic comparison only where approved, without stress-testing live services.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.
