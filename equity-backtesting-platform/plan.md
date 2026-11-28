# Indian Equity Backtesting Platform — Implementation Plan

**Project:** 14/30  
**Repository:** `trading-india/equity-backtesting-platform`  
**Status:** MVP implemented in fixture mode only (28 November 2026). Offline, synthetic data, simulation only; no broker, exchange or live integration exists. Checked boxes below were verified by the commands named next to them; see [`README.md`](README.md) and [`docs/assumptions.md`](docs/assumptions.md) for what was not verified.  
**Target stack:** Python, Polars, Parquet, DuckDB, event-driven simulator  
**Baseline:** [Repository engineering contract and source register](../PLAN.md) (28 November 2026)

## 1. Problem and intended outcome

Point-in-time NSE/BSE equity research with Indian calendars, costs, corporate actions and realistic execution assumptions.

### MVP boundary

- Build the smallest reproducible vertical slice with synthetic inputs and a local demo.
- Integrate permitted read-only services or documented sandbox endpoints only where relevant and explicitly configured. An existing trading account does not guarantee API entitlement.
- Cover NSE/BSE cash equities first where applicable, adding F&O and other segments only after verifying instrument and provider capabilities. For derivatives-specific projects, start with one supported index options universe and extend deliberately.
- No production trading, funds transfers, guaranteed returns, unsupported data collection, or commercial redistribution. The MVP may run entirely offline.

## 2. Dependencies and reuse strategy

### Prerequisite projects
- [NSE-BSE Instrument Master Service](../instrument-master-service/plan.md)
- [Indian Trading Tax & Cost Engine](../trading-tax-cost-engine/plan.md)
- [Indian Tick Data Replay Engine](../tick-data-replay-engine/plan.md)

Use versioned fixture contracts while prerequisite projects are under development. Replace fixture integrations with compatible adapters; do not require a full platform deployment to run this project.

### Existing GitHub foundations
- [Trading-Software/projects/06-event-driven-backtesting-engine](https://github.com/vaibhavkapur/Trading-Software/tree/main/projects/06-event-driven-backtesting-engine) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.
- [Trading-Data-Infrastructure/financial-corporate-actions-engine](https://github.com/vaibhavkapur/Trading-Data-Infrastructure/tree/main/financial-corporate-actions-engine) — inspect existing interfaces, tests and licensing before reusing. Prefer an adapter or shared package over duplicated implementation.

## 3. Architecture and data contracts

```text
Licensed/fixture bars and events → universe → signal → simulated orders → fills/costs → ledger → report
```

### Key contracts
- `Bar(as_of, available_at)`
- `CorporateAction`
- `Signal`
- `SimOrder`
- `Fill`
- `BacktestRun(manifest, seed)`

Contract requirements:

- Assign explicit schema versions and stable IDs; validate at ingestion and service boundaries. Define error codes for invalid input, missing capabilities, stale inputs, permissions and unavailable sources. Mark unknown values rather than coercing them to zero.
- Preserve source, effective date, observation time, ingestion time and execution mode where relevant. Store monetary values as exact decimals or fixed-point integers; preserve missing values and instrument units.
- Keep fixture providers independent of network access. Separate any credentialed adapters from core business logic; provide timeouts, bounded retries for safe reads, redaction and explicit configuration validation. Never retry an ambiguous order write blindly.

### Proposed project layout

```text
equity-backtesting-platform/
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

> **Implementation note (28 November 2026).** The five milestones were built and verified together in one pass, not delivered as five separately reviewed changes; this directory was not under version control at the time. The notes after each box say where the evidence is. All of it is exercised by `make ci`, `make demo` and `make report`.

### M1 — Build versioned trading calendar, instrument universe and point-in-time data schema

- [x] Implement the milestone in the core and relevant adapter(s). — `domain/calendar.py`, `domain/contracts.py`, `domain/pit.py`, `domain/dataset.py`, `adapters/dataset_io.py`, `adapters/pit_store.py`
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `tests/unit/test_calendar_and_costs.py`, `tests/contract/`, `tests/scenarios/test_holiday_no_trading.py`, `tests/integration/test_pit_and_adapters.py`
- [x] Demonstrate the change using the preceding milestone as the baseline. — No preceding milestone. `validate` and `pit-query` on the generated dataset show a bar before and after its correction ([runbook](docs/runbook.md#ask-what-was-known-at-an-instant))

### M2 — Model splits/dividends, delistings and explicit execution lag

- [x] Implement the milestone in the core and relevant adapter(s). — `services/simulator.py`, `domain/ledger.py`, `adapters/tdi_corporate_actions.py`
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `tests/scenarios/test_split_preserves_value.py`, `test_delisting_not_dropped.py`, `test_no_lookahead.py`; `fixtures/tdi/`
- [x] Demonstrate the change using the preceding milestone as the baseline. — The golden run takes the M1 dataset through a next-session fill, a dividend, a split and a delisting, worked by hand in [`fixtures/README.md`](fixtures/README.md)

### M3 — Add fill policies, volume limits, fees and mark-to-market ledger

- [x] Implement the milestone in the core and relevant adapter(s). — `domain/execution.py`, `domain/costs.py`, `domain/ledger.py`
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `tests/scenarios/test_fees_and_slippage.py`, `tests/unit/test_ledger_and_metrics.py`, `tests/unit/test_calendar_and_costs.py`
- [x] Demonstrate the change using the preceding milestone as the baseline. — "What frictions cost" in `reports/report.md`: the same run with no slippage, charges or volume cap (the M2 simulator) against each friction added

### M4 — Implement walk-forward evaluation and benchmark comparison

- [x] Implement the milestone in the core and relevant adapter(s). — `services/walkforward.py`, `domain/metrics.py`
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `tests/integration/test_walk_forward.py`, `tests/unit/test_ledger_and_metrics.py`
- [x] Demonstrate the change using the preceding milestone as the baseline. — `make demo` and `make report` show the single M3 run next to the chained out-of-sample result and the benchmark

### M5 — Export reproducible config, metrics and caveats

- [x] Implement the milestone in the core and relevant adapter(s). — `services/report.py`, `adapters/run_store.py`, `app.py` (`verify_run`), `scripts/make_report.py`
- [x] Add targeted fixtures, tests and failure handling; update architecture and assumptions. — `tests/scenarios/test_reproducibility.py`, `tests/integration/test_cli.py`, `tests/integration/test_scripts_and_examples.py`
- [x] Demonstrate the change using the preceding milestone as the baseline. — `verify` re-runs the M4 demo run from its manifest and passes nine checks; the same evidence hash was reproduced from a clean copy

## 5. Verification and acceptance criteria

### Project-specific required scenarios

- [x] No same-bar lookahead — prove with an automated assertion or reproducible report. — `tests/scenarios/test_no_lookahead.py` (15 tests)
- [x] Split preserves economic value — prove with an automated assertion or reproducible report. — `tests/scenarios/test_split_preserves_value.py` (10 tests)
- [x] Holiday has no trading — prove with an automated assertion or reproducible report. — `tests/scenarios/test_holiday_no_trading.py` (13 tests)
- [x] Fees and slippage reduce P&L appropriately — prove with an automated assertion or reproducible report. — `tests/scenarios/test_fees_and_slippage.py` (16 tests, amounts computed by hand)
- [x] Same seed/config reproduces results — prove with an automated assertion or reproducible report. — `tests/scenarios/test_reproducibility.py` (19 tests); `verify`
- [x] Delisted instruments not silently removed — prove with an automated assertion or reproducible report. — `tests/scenarios/test_delisting_not_dropped.py` (14 tests)

`make mutation-check` breaks each of these behaviours in a scratch copy of the code and confirms that a test fails (12 of 12 defects caught).

### Shared verification gates

- [x] Unit tests cover domain invariants, malformed input and relevant boundary conditions. — `tests/unit/` (97 tests)
- [x] Contract tests verify schema compatibility and explicit unsupported-capability behavior using synthetic broker/provider fixtures. — `tests/contract/` (54 tests) and the provider sample in `fixtures/tdi/`. There is no broker fixture because there is no broker adapter.
- [x] Integration/scenario tests verify restart or rerun behavior, partial/unavailable inputs and error propagation wherever applicable. — `tests/integration/` (71 tests): rerun idempotence, interrupted write, missing and tampered inputs, error codes and exit statuses
- [x] Run lint, formatting, dependency/security scanning and secret scanning in offline CI. No real credentials or account data are required. — `make ci` runs offline: ruff (including its security rules), format check, lock-file check, secret scan, all tests. No CI service is configured. The online advisory lookup (`make audit`) reports one advisory in a development dependency, accepted with a mitigation in [`docs/assumptions.md`](docs/assumptions.md#dependencies).
- [x] Record performance or numerical accuracy evidence using a documented workload, seed, baseline, environment and units appropriate to this project. Set targets from observed fixture results; do not invent production SLAs. — Accuracy: the hand-calculated golden run. Performance: `make bench`, recorded in [`docs/assumptions.md`](docs/assumptions.md#performance)
- [x] Reproduce the demo from a clean checkout; `make report` exports machine-readable results and assumptions, not just a success banner. — A clean copy of the tree with a fresh environment from `requirements.lock` gave the same run id, result hash and evidence hash. It was a file copy, not a git checkout, and used `VENV=.venv-check`; the default `.venv` name could not be exercised in the build sandbox.

## 6. Observability and operational behavior

- Instrument request/job counts, success and failure categories, processing duration, source freshness/coverage and any project-specific correctness failures. Use correlation IDs without account identifiers or private payloads.
- Provide health or job-status output, structured redacted logs, and diagnostics sufficient to explain incomplete results. Use bounded queues, deadlines and cancellation where relevant. Fail closed for invalid credentials, unclear permissions or unsafe write requests.
- Document setup, mode configuration, local reset, common failure diagnosis, data deletion and recovery procedures. CI must use mocks; opt-in broker checks must enforce documented rates and host allowlists.

## 7. Demo and deliverables

- [x] A local example that demonstrates the stated outcome on generated Indian-market fixtures, plus at least one project-specific failure scenario. — `make demo`, `make example`, `make failure-demo` (12 failures, each refused with its code)
- [x] Public README with a quickstart, diagram, supported features, scope limits and distinction between implemented vs planned functionality. — [`README.md`](README.md)
- [x] Example request/result or report with exact values explained by fixtures; use a dashboard only when it advances the project. — [`fixtures/README.md`](fixtures/README.md), `fixtures/golden/`
- [x] Versioned configuration, automated verification commands and a redacted validation report. If broker tests were not performed, clearly label them unverified. — `configs/demo.json`, `verify`, `reports/report.{json,md}`. **Broker tests were not performed: there is no broker integration, and fee rates and the holiday list are unverified.**

## 8. Stretch goal (after MVP acceptance)

Add portfolio-level walk-forward stress scenarios and licensed tick replay integration.

## 9. References and unresolved assumptions

- [Shared broker API, MCP, SEBI/NSE and market-data references](../PLAN.md#provider-integration-references).
- Verify endpoint versions, account/API entitlements, data rights, exchange/session rules and provider-specific constraints against current official documentation before use. Record actual checks and source URLs in `docs/assumptions.md`.
- The proposed stack, contracts, dependency order and scope are design recommendations, not confirmed user requirements. Do not infer SAAT's infrastructure or integrate its assets without separate permission.
