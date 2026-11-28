# Agentic Trading Platform India

An agent that researches Indian instruments and drafts a paper order, and a separate deterministic gate that decides whether that order may be approved and sent. Nothing is sent without the account owner approving the exact terms, and each approval can be used once.

**Status: fixture-mode MVP.** Everything runs offline on invented instruments, prices and holdings, against a simulated venue. There is no broker connection, no live or sandbox mode, and no code path that can place a real order. See [implemented, planned and unverified](#implemented-planned-and-unverified).

## Quickstart

Needs Go 1.24+, Python 3.12+, Node 20.19+ and `make`. `make setup` downloads dependencies once; everything after that is offline. (Built and tested with Go 1.27.1, Python 3.12 and Node 20 on macOS; other versions and platforms are untested. Go 1.27.1 has open standard-library advisories, so prefer the latest Go patch release; see [dependency audits](docs/assumptions.md#dependency-audits).)

```bash
make setup     # Python deps into .venv, console deps into web/node_modules, gate into bin/
make demo      # walks the six required scenarios against a throwaway gate
make report    # runs every offline check and writes reports/validation-report.{json,md}
```

To use it interactively, start three processes in three terminals and open <http://127.0.0.1:5173>:

```bash
make run-gate    # policy gate and simulated venue, 127.0.0.1:8080
make run-agent   # agent API, 127.0.0.1:8000
make run-web     # approval console, 127.0.0.1:5173
```

Type `Buy 10 shares of MERUBANK`. The agent asks which listing and which product you mean, then shows a proposal: BUY 10 NSE:MERUBANK, limit ₹2,450.50, value ₹24,505.00, estimated charges ₹29.09. Approve it, send it, and open the audit trail. [`examples/`](examples/README.md) explains where each of those numbers comes from and has a script that does the same over HTTP.

Other targets: `make lint`, `make test`, `make integration-test`, `make eval`, `make bench`, `make mutation`, `make security` (needs network), `make help`.

## How it works

```mermaid
flowchart LR
    user([Account owner])
    subgraph agentzone [Agent zone: Python, no authority to approve or send]
        planner[Planner<br/>rules or LLM] --> draft[TradeIntent draft<br/>strict schema]
        draft --> ground[Grounding and<br/>instrument resolution]
        ground --> tools[Read-only tool gateway<br/>six tools, allowlisted transport]
        tools --> build[OrderProposal<br/>evidence digest and terms hash]
    end
    subgraph gatezone [Gate zone: Go, system of record]
        policy[Policy evaluation<br/>34 deterministic checks]
        approval[One-use approval<br/>bound to the terms hash]
        venue[Simulated paper venue]
        audit[(Hash-chained<br/>audit log)]
        policy --> approval --> venue
        policy -.-> audit
        approval -.-> audit
        venue -.-> audit
    end
    user -- "plain-language request" --> planner
    build -- "register (agent credential)" --> policy
    user -- "approve exact terms, then send<br/>(owner credential)" --> approval
```

The request becomes a `TradeIntent`. The planner, whether the rule parser or a language model, can only fill in a strict schema and ask for one of six read-only tools. Its draft is then checked against the user's own words: a quantity, price, side or instrument the user did not state is refused, not trusted. Instrument names and other tool output are carried as data and never interpreted.

The agent builds an `OrderProposal` with a `terms_hash` over every field that determines what would execute, and registers it with the gate. The gate recomputes the hash, runs its policy checks on its own data (quote freshness, price bands, limits, funds, session, rate caps) and records a `PolicyDecision`.

The owner approves with a separate credential, naming the hash of the terms they saw. The gate returns a one-use `Approval` token. Redeeming it re-runs every check, and only then does the gate place one order with the simulated venue and return a `PaperExecution`. Placing an order has no HTTP route of its own, and the agent's credential cannot approve or redeem. Every step is appended to a hash-chained audit log from which a decision can be reconstructed and its policy evaluation replayed.

Details: [docs/architecture.md](docs/architecture.md). Operating it: [docs/runbook.md](docs/runbook.md). What was assumed and what was checked: [docs/assumptions.md](docs/assumptions.md).

## The six required scenarios

Each is asserted by automated tests and by the evaluation suite; `make demo` shows them step by step.

| Scenario | What happens | Where it is proven |
| --- | --- | --- |
| Ambiguous instrument requires clarification | `MERUBANK` is listed on NSE and BSE; the agent asks and proposes nothing | eval `S1`, `tests/unit/test_agent.py`, `tests/scenarios` |
| Model cannot call order APIs directly | The planner has no order tool; the transport refuses unlisted routes; the agent credential gets `403 SCOPE_DENIED`; order placement has no route | eval `S2`, `tests/unit/test_tools_and_transport.py`, Go `httpapi` and `gate` tests |
| Changed price or quantity invalidates approval | A revised proposal has a new hash and revokes the earlier approval; a token cannot be redeemed for other terms | eval `S3`, Go `approval` and `gate` tests |
| Stale quotes and risk failures block | A quote older than 5 s, a moved price, or an order over a limit is denied at proposal and again at execution | eval `S4`, Go `policy` tests |
| Duplicate approval cannot submit twice | The second redemption gets `409 APPROVAL_CONSUMED`, also after a restart and under concurrent attempts | eval `S5`, Go `gate` tests |
| Audit reconstructs decision | `GET /v1/audit/reconstruct` rebuilds the request, evidence, decisions, approval and execution from the log, and replays each policy decision | eval `S6`, Go `gate` tests |

## Implemented, planned and unverified

**Implemented and tested**

- Rule-based planner for one cash-equity order per request: buy or sell, quantity or rupee amount, optional limit price, CNC or MIS, INR in paise, lot and tick sizes.
- Read-only tool gateway and an HTTP transport that refuses every route not on its allowlist.
- Go policy gate: 34 checks, a synthetic fee schedule, one-use approvals, supersede and revoke, kill switch, rate caps, hash-chained audit log with reconstruction and replay, restart recovery.
- Simulated venue with fills, rejects and fault injection, including an order write whose outcome is unknown. Such a write is never retried; its status is read instead.
- React approval console that recomputes the terms hash in the browser before allowing approval, behind a local proxy that keeps credentials out of the browser.
- Evaluation suite (prompt injection, stale data, approval replay), mutation checks, secret scan, performance measurements.

**Planned, not built**

- Broker or exchange connectivity of any kind, and the `paper`, `sandbox` and `live_read_only` modes. Both services refuse to start in them.
- Derivatives. The instrument fixture has one future so that refusing it can be tested.
- Market orders, order modification and cancellation, multi-leg or multi-order requests.
- Adapters for the prerequisite projects named in the plan. Their roles are filled by fixture contracts here.
- The stretch goal (a multi-agent research committee).

**Present but unverified**

- The LLM planner (`ATP_PLANNER=llm`) is tested only against scripted responses. It has not been run against a real model.
- The session hours, holiday list, rate caps and fee schedule are this project's own placeholders, not verified exchange, broker or regulatory values.
- Dependency vulnerability audits (`make security`) need network access and are not part of the offline report. A manual run on 28 November 2026 was clean for Python and npm, and found six open standard-library advisories in the Go 1.27.1 toolchain used to build the gate; see [docs/assumptions.md](docs/assumptions.md#dependency-audits).

## Layout

```text
gate/        Go policy gate: contract, policy, approval, venue, audit, store, httpapi
src/atp_india/   Python agent: domain, planner, tools, adapters, agent, api, evals, harness
web/         React approval console and its local proxy
config/      versioned policy and synthetic fee schedule
fixtures/    synthetic instruments, quotes, portfolio and cross-language hash vectors
tests/       Python unit, contract, integration and scenario tests
examples/    worked example and an HTTP walkthrough script
scripts/     secret scan, mutation check, console test-data generator
reports/     machine-readable evidence written by make targets
docs/        architecture, runbook, assumptions
```

## Safety notes

This is a prototype for studying controls around an agent. It is not investment advice, not a compliance certification, and not evidence that any order would be accepted by a broker or exchange. The default credentials are public placeholders that both services accept only on loopback.
