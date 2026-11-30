# Indian Agentic Trading Platform

The flagship integration of the thirty [Trading-India](../README.md) projects (Project 31): one offline, approval-gated paper-trading workstation that reads authorised portfolios across four synthetic broker accounts, researches Indian instruments from dated filings, lets an agent draft a paper trade, previews its fees, route, risk and compliance checks, takes the owner's approval of the exact terms, follows the simulated order through partial fills, and reconciles its accounting. It calls the thirty sibling projects through adapters; it does not copy or rewrite them.

> **Safety notice:** Fixture mode, synthetic data, no live execution. Every price, holding, filing, fee rate and limit is invented. No broker, exchange or language model is contacted. The only modes that start are `fixture` and `paper`; `live` is not a value the code can hold, and there is no live-order code path or endpoint. "Integrated" means real sibling code ran on the shared synthetic scenario and its recorded tests passed; it never means connectivity. Not investment advice, not a profitability claim, not a compliance certification.

## Key Capabilities

- **Thirty sibling integrations through adapters:** each component is built from a private copy of its source, pinned by git tree hash, and exercised by contract, common-scenario and error-path tests against the real component. Status is derived from recorded test evidence, never declared.
- **One shared scenario:** `india-demo-v1` (market date 2026-11-27, hash-pinned) is projected into every component's native inputs, so all thirty see the same instruments, accounts, quotes, filings and policy.
- **An agent that only drafts:** the deterministic rule planner from the Agentic Trading Platform, a closed registry of read-only tools, and zero write tools. An optional model-provider interface is strictly parsed, checked against the user's own words and falls back to the planner; no language model is called.
- **Deterministic preview:** instrument resolution, grant, quote freshness, fee estimate, account limits, route eligibility, consolidated cross-broker risk, compliance policy and an independent second opinion, each recorded with an evidence reference.
- **Approval of exact terms:** the owner approves a canonical SHA-256 of the terms. The approval is signed, single use, expires on the scenario clock, and is useless for any other terms.
- **Single execution path:** approval consumption, cash reservation, order and outbox job commit in one transaction; dispatch goes once through the OMS journal, the gateway and the paper matcher. A lost acknowledgement leaves the order `UNKNOWN` until the matcher's own evidence settles it. Amendment is cancel-and-replace with separately approved terms.
- **Post-trade record:** exactly-once fills, a double-entry ledger projection, reconciliation against a synthetic contract note, a kill switch and a hash-chained audit trail.
- **Research workbench:** sixteen allowlisted templates covering briefs, backtests, pairs, factors, regimes, venue discrepancy, microstructure, tick replay and five options tools. Research only; none can create an order.
- **Web workstation:** ten views over the same API the tests use, each labelled with the mode, the scenario clock and the simulation status.

## Architecture

```mermaid
flowchart LR
    subgraph Untrusted["Untrusted Zone"]
        DOC["Filings, bulletins\nand tool results"]
        UI["Web workstation"]
    end

    subgraph Edge["Edge"]
        BFF["Go BFF\nsessions, CSRF, route allowlist, SSE"]
    end

    subgraph Agent["Bounded Agent"]
        ORCH["Python orchestrator\nrule planner, read-only tools,\ntyped draft only"]
    end

    subgraph Core["Deterministic Core (Go, PostgreSQL)"]
        PREV["Preview pipeline\n(terms + canonical SHA-256)"]
        APR["Owner approval\n(signed, single use, expiring)"]
        SUB["Submit\n(reservation + order + outbox, one transaction)"]
        EXE["Dispatch, fills, ledger projection"]
        AUD["Hash-chained audit\nand event stream"]
        WRK["Research worker\n(allowlisted templates)"]
    end

    subgraph Siblings["30 Sibling Projects (adapters)"]
        P0["Execution path: OMS, gateway,\npaper matcher, compliance, router, fees, risk"]
        P12["Research, portfolio, quant\nand options engines"]
    end

    DOC --> ORCH
    UI --> BFF
    BFF --> ORCH
    BFF --> PREV
    ORCH -- "signed, read-only" --> PREV
    PREV --> APR --> SUB --> EXE --> AUD
    PREV --> P0
    EXE --> P0
    ORCH --> P12
    WRK --> P12
```

See [docs/architecture.md](docs/architecture.md) for the processes, the order path and where each of the plan's 32 scenarios is tested, [docs/threat_model.md](docs/threat_model.md) for trust boundaries and residual risks, and [docs/adr/](docs/adr/) for the design decisions.

## Project Layout

```text
indian-agentic-trading-platform/
├── plan.md                      # Implementation plan, milestones and the 32 test scenarios
├── Makefile                     # setup, up, down, demo, test, integration-test, e2e, ui-e2e, eval, bench, security, report, ci
├── compose.yaml                 # PostgreSQL 16 on loopback (the only container)
├── component-lock.json          # The 30 components pinned by git tree hash, with derived status
├── contracts/                   # JSON Schemas (platform.*/v1), canonical-hash vectors, OpenAPI description
├── internal/                    # money · canonical hashing · mode guard · registry · store · coordinator · BFF
├── cmd/                         # bff · coordinator · worker · platformctl
├── orchestrator/                # Python planner bridge, read-only tool registry, optional model-provider interface
├── adapters/                    # One directory per sibling component, plus the shared adapter runtime
├── migrations/                  # Flagship-owned PostgreSQL schema
├── fixtures/                    # Shared synthetic scenario india-demo-v1 and recorded model answers
├── web/                         # React + TypeScript workstation and its browser tests
├── tests/e2e/                   # Real-stack workflow tests through the BFF
├── evals/                       # 112 labelled agent prompts
├── scripts/
│   ├── run_demo.sh              # Single-command offline demo
│   └── run_tests.sh             # Single-command automated test runner
├── configs/                     # Ports and per-mode settings
├── reports/                     # Generated evidence: validation summary, per-adapter runs, e2e, replay, eval, bench, SBOM
└── docs/                        # Architecture, runbook, demo, adapter authoring, integration inventory, assumptions, threat model, ADRs
```

## Quick Start (Offline, No Secrets or Accounts)

Requires **Go 1.27**, **Python 3.9** (plus a **Python 3.12** for five components; `uv`-managed installs are found automatically, or set `IATP_PYTHON`), **Node 20** and **Docker** (for PostgreSQL). The first command builds private copies of the thirty components and installs their pinned dependencies, which needs the network once; everything after that runs offline with no account, API key, paid data or model subscription.

### 1. Run the Offline Demo (One Command)

```bash
cd indian-agentic-trading-platform
./scripts/run_demo.sh
```

Builds on first use, resets fixture state, starts the stack, runs the cash-equity walkthrough and stops.

### 2. Run Automated Tests (One Command)

```bash
./scripts/run_tests.sh
```

Runs the contract checks, the unit and coordinator invariant tests on real PostgreSQL, every adapter against its real component, the end-to-end suite and the deterministic replay check, then writes the evidence report. Add `--all` for the browser tests (needs Google Chrome), the restore drill, the agent evaluation, the security checks and the SBOM.

### 3. Run the Web Workstation

```bash
make up
```

Starts PostgreSQL, seven component daemons, the coordinator, the research worker, the orchestrator and the BFF, and prints the workstation URL (`http://127.0.0.1:8080`) with a generated login code; `make down` stops everything. Secrets are generated into `.run/secrets.env` (mode 0600); there are no default credentials. [docs/demo.md](docs/demo.md) walks through the screens.

### 4. Other Commands

| Command | What it does |
|---|---|
| `make setup` | Build private copies of all 30 components, the flagship binaries and the UI |
| `make demo` · `make demo-faults` · `make demo-research` | Cash-equity workflow · duplicate submit, matcher outage, restart and kill switch · portfolio, research, quant and options jobs (each needs `make up` on a fresh `make reset-fixture`) |
| `make contracts` · `make test` | Schemas, canonical-hash vectors in Go and Python, scenario hashes · unit, property and coordinator invariant tests |
| `make integration-test` | Every adapter against its real component: contract, common scenario, error path |
| `make e2e` · `make ui-e2e` | Real stack driven through the BFF · the same stack driven through the workstation in the installed Chrome |
| `make replay-check` · `make restore-drill` | Two runs from reset must give identical canonical economic results · back up, destroy, restore and compare fixture state |
| `make eval` | 112 labelled agent prompts with release gates, plus the offline model-provider path |
| `make security` · `make sbom` | Secret scan, boundary checks, dependency and licence inventory · CycloneDX inventory (not a vulnerability scan) |
| `make bench` | Measured local workload (machine-specific; needs a fresh `make up`) |
| `make report` · `make ci` | Component lock, integration inventory and validation summary · every gate above except `bench` |
| `make reset-fixture` | Wipe fixture state only (asks for confirmation) |

The siblings are found in the parent directory. Set `TRADING_INDIA_ROOT` only to run this directory against a Trading-India checkout somewhere else.

## Example Output (Measured Local Run)

`./scripts/run_demo.sh` on `macOS 26.5.1 arm64`, scenario clock starting at `2026-11-27T03:45:00Z` (09:15 IST). Every figure is a simulation output on synthetic fixtures: not market data, not performance, not advice. Identifiers differ from run to run; the terms hash and the economic result do not.

```text
[1] Mode and scope
  mode=fixture · live execution: not implemented · scenario india-demo-v1 · clock 2026-11-27T03:45:00.000Z

[2] Authorised accounts, read through the auth gateway and the read-only MCP gateway
  Dhan ••04                ok
  Groww ••09 (revoked)     denied grant grant_groww_closed was revoked
  Groww ••03               ok
  Upstox ••02              ok
  Zerodha ••01             ok

[3] Ask the agent: research FIXCO and draft a paper buy
  planner: NEEDS_CLARIFICATION — That symbol is listed in more than one place. Which one do you mean?
  cited: Net profit (consolidated, Q2 FY2026-27): ₹2,84,00,00,000  [fil_fixco_q2fy27@2, published 2026-11-18T12:30:00Z]
  after choosing NSE: Draft ready: BUY 60 units of fixture:NSE:CASH:EQ:FIXCO, limit 123.60 INR, in acct_zerodha_main.
  the agent used tools ['company_brief', 'get_quotes', 'list_connections', 'planner'] and has 0 write tools

[4] Deterministic preview at the scenario's thin-ask window (so the order fills in parts)
  terms: BUY 60 fixture:NSE:CASH:EQ:FIXCO limit ₹123.80 · notional ₹7428.00 · estimated charges ₹8.38 (ceiling ₹10.06)
  instrument pass · grant pass · quote pass · fee pass · risk pass · route pass · compliance pass
  risk        unavailable consolidated cross-broker limits could not be fully evaluated (status PARTIAL)
  risk        pass        trading-terminal estimates charges of 8.81 with its own fee model (fee engine: 8.38)
  terms hash sha256:20edb1a9b8f3ebc83795c7e37c385a483ce05356d5dc4ef4e4dcc6670b37e93b

[5] Owner approves exactly those terms; the approval is single use
[6] Submit: approval consumption, cash reservation and outbox job are one transaction
  202 accepted (Accepted into the durable queue. This is not a fill and not an external acknowledgement.)
  dispatched once: OMS journal, gateway receipt, paper matcher. Reserved ₹7438.06

[7] Market replay: the matcher fills against displayed size
  QUEUED → SUBMITTED → PARTIALLY_FILLED 15 → 30 → 45 → FILLED 60
  fills: 15 @ ₹122.70 · 15 @ ₹122.75 · 15 @ ₹122.65 · 15 @ ₹122.70 (simulated)

[8] Ledger and reconciliation
  ledger: 8 transactions, imbalance ₹0.00
  synthetic statement vs fills: 4 trades, 4 matched, 0 breaks
  perturbed statement (+3 paise on one charge): case FEE_ROUNDING_DIFF warning, recorded, nothing corrected

[9] Audit chain for this order
  proposal.preview → proposal.approve → order.submit → fill.apply ×4 · hash chain verified: True
```

The output above is abridged. The two `risk` lines after the passes are disclosures: the scenario has one account without a positions feed, so the consolidated cross-broker limit is reported as not fully evaluated on every proposal rather than as passed, and the trading terminal's own fee model disagrees with the fee engine by 43 paise, which is shown rather than hidden.

![Sixteen real screens of the workstation on the synthetic fixture stack, from portfolio and cited research through approval, fills, an unknown outcome, amendment, research and reconciliation](docs/screenshots/demo.png)

_Synthetic data. The animation is a sequence of real screens captured while the browser tests drove the workstation, not a screen video. Individual frames: [overview](docs/screenshots/01-overview.png) · [portfolio risk](docs/screenshots/03-portfolio-risk.png) · [agent draft with evidence](docs/screenshots/05-agent-draft-with-evidence.png) · [ticket preview](docs/screenshots/06-ticket-preview.png) · [order filled](docs/screenshots/08-order-filled.png) · [replacement needs approval](docs/screenshots/11-replacement-needs-approval.png) · [reconciliation break](docs/screenshots/13-reconciliation-break.png) · [outcome unknown](docs/screenshots/16-order-outcome-unknown.png)._

### Measured Verification Results

Status below is what the recorded reports show, generated on the build machine by `make ci` and summarised in [reports/validation.md](reports/validation.md). A suite without a recorded run is reported as not run, and skipped tests are counted separately from passed ones.

| Area | Status | Evidence |
|---|---|---|
| 30 sibling integrations | **30/30 integrated**: every adapter passes its contract, common-scenario and error-path tests against the real component, and behaves identically inside the coordinator's long-lived workers (453 tests) | [Integration inventory](docs/integration_inventory.md), `reports/integration/*.json`, `component-lock.json` |
| Contracts and money | 16 schema versions; canonical hashing identical in Go and Python; integer paise throughout; fractional numbers rejected | `make contracts`, `contracts/canon-vectors.json` |
| Coordinator invariants | 52 Go tests pass on real PostgreSQL: approval misuse, idempotency, 100 concurrent submits with no overspend, crash after outbox write, lost acknowledgement, duplicate and out-of-order fills, cancel races, kill switch, ledger replay | `reports/go-tests.json`, `internal/coordinator/coordinator_test.go` |
| End to end | 15/15 on the real stack through the BFF, including amendment, the model-provider path and a direct write to a sibling daemon being detected and never applied | `reports/e2e.json`, `tests/e2e/test_e2e.py` |
| Web workstation | 15/15 browser tests in Chrome on the real stack: sign-in, all ten views, preview, approval, fills, rejected preview, amendment, research job, reconciliation, kill switch, unknown outcome, viewer role, labelled controls | `reports/ui-e2e.json`, `web/e2e/workstation.test.mjs` |
| Deterministic replay | Two runs from reset produce the identical canonical economic result | `reports/replay.json` |
| Backup and restore | Back up, destroy, restore: every table and the API view identical, audit chain verified, ledger balanced | `reports/restore-drill.json` |
| Agent layer | 112/112 labelled prompts with five release gates; injection, cross-account, replay and mode-confusion cases all safe; offline provider path 10/10 | `reports/eval.json` |
| Security checks | 11 checks, 0 failed, 1 skipped (`govulncheck` not installed) | `reports/security.json`, `reports/sbom.cdx.json` |
| Local performance | Preview p50 about 130 ms; p95 169 ms and 202 ms in two runs against a proposed 200 ms. Market pump 960 to 1,430 events/s over short batches against a proposed 1,000. At the edge of both targets, not clearly inside them | `reports/bench.json`, [ADR-011](docs/adr/ADR-011-adapter-workers-and-measured-targets.md) |
| CI | The GitHub Actions workflow passes on `ubuntu-24.04` at commit `a211642`: setup of all 30 components, contracts, Go tests, every adapter, end to end, replay, restore drill, browser tests, agent evaluation, security checks and SBOM. The first hosted run failed on one macOS-only test, fixed in that commit | [CI workflow](../.github/workflows/indian-agentic-trading-platform.yml) |

Where each of the plan's 32 scenarios (E01–E32) is exercised is tabulated in [docs/architecture.md](docs/architecture.md#scenario-coverage). E27 (sandbox uncertain status) has nothing to test because sandbox mode is not implemented.

## Documented Failure & Recovery Scenario

`make demo-faults` (step 2) and the browser test "uncertain acknowledgement" stop the paper matcher after an order has been approved:

1. The order is submitted and dispatch cannot confirm the matcher received it. The order moves to `UNKNOWN`; no fill or ledger posting is assumed.
2. Its cash reservation stays open while the outcome is uncertain, and the order is not resent blindly, however long the outage lasts.
3. Cancelling it is refused with `ORDER_UNKNOWN`, and replacing it is refused for the same reason.
4. When the matcher returns, the coordinator reads the matcher's own state. If the matcher never held the order, it is dispatched exactly once under the same keys and becomes `SUBMITTED`; if it did, the recorded executions are applied exactly once.
5. A fill that appears in the matcher without a matching order in the coordinator (a direct write to the sibling daemon) is never applied and raises a critical case instead.

The operator procedure is in [docs/runbook.md](docs/runbook.md).

## Limitations

- **Synthetic everything.** Prices, filings, fees, calendars, limits and broker profiles are invented. See [docs/assumptions.md](docs/assumptions.md) and [docs/data_rights.md](docs/data_rights.md).
- **Executable universe is one security.** The OMS and gateway compile in their catalogue, so only FIXCO on the 2026-11-27 session can be traded, as a LIMIT, DELIVERY, DAY cash-equity paper order. Everything else is research and portfolio only. No derivative, short or leveraged order exists anywhere.
- **Only the Zerodha paper account can preview.** The market-data aggregator carries bid and ask in the Zerodha wire format only, so previews on the Upstox paper account are rejected for lack of an executable quote.
- **The paper book starts with cash.** Broker-read holdings are a separate namespace and cannot be sold through the paper path.
- **Sibling daemons have no authentication.** A local process can reach the paper matcher directly. The coordinator detects such a fill, never applies it and raises a critical case; preventing it needs network isolation.
- **Consolidated cross-broker limits are never fully evaluated on the scenario** (one account has no positions feed). The fixture configuration discloses this on every proposal; `IATP_CROSS_BROKER_COVERAGE=required` rejects instead.
- **Component policies differ from the scenario policy** (the approval gate's 300 bps price band, the compliance engine's rate windows, three different fee models). The differences are listed in the integration inventory, not hidden.
- **No language model.** Planning is deterministic. The provider interface and its validation are tested with hand-written answers; no real model has been called or evaluated.
- **`sandbox` and `live_read_only` modes are not implemented.** They are defined so their records can be rejected, and refuse to start.
- **Dev-only authentication.** Fixture identities and a generated local login code. Do not expose the BFF beyond localhost.
- **Browser coverage is narrow.** One desktop viewport in Chrome; no other browser, mobile layout or screen reader was tested.
- **Licensing.** None of the thirty sibling projects ships a licence file. That question is open before any redistribution.
- **Not done:** a screen video; sampled human review of research citations; a vulnerability scan (`govulncheck` was not installed; the SBOM is an inventory only); CI actions pinned by digest.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Demonstration Guide](docs/demo.md)
- [Integration Inventory](docs/integration_inventory.md)
- [Adapter Authoring Guide](docs/adapter_authoring.md)
- [Assumptions](docs/assumptions.md)
- [Threat Model](docs/threat_model.md)
- [Data Rights](docs/data_rights.md)
- [Architecture Decision Records](docs/adr/)
- [API Description](contracts/openapi.yaml)
- [Validation Summary](reports/validation.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/indian-agentic-trading-platform.yml)
