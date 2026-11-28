# Options Strategy Assistant

Explore hypothetical NIFTY index options against a dated synthetic chain. Describe a position in plain English or submit typed legs. The assistant resolves expiry, strike and option right, then returns expiry profit and loss, portfolio Greeks, shocked margin estimates and a risk explanation.

## Quickstart

From this directory with Python 3.12 and Make:

```sh
make setup
make demo
make report
make ci
```

`make setup` installs exact pins from PyPI on the first run. For a disconnected machine, provision compatible wheels with `make wheels`, transfer the wheelhouse and run `make setup-offline`. Override the interpreter with `make setup PYTHON=/path/to/python3.12`.

Open `reports/payoff.html` to explore the call spread. It contains its own Plotly runtime. The machine-readable [validation report](reports/validation.json) includes exact paise amounts, the source inputs, a rejected scenario and pricing checks.

## Example

> Long 1 lot NIFTY 25000 call expiring 2026-12-15 and short 1 lot NIFTY 25200 call expiring 2026-12-15

At 50 units per synthetic lot, the two premiums of ₹120 and ₹45 produce a ₹3,750 net debit. Modeled fees total ₹40. At settlement levels up to 25,000 the loss is ₹3,790. At or above 25,200 the gain is ₹6,210. The gross margin proxy is ₹156,000 because this fixture charges each leg separately. A standalone uncovered short call produces an explicit unbounded-loss warning.

```sh
PYTHONPATH=src .venv/bin/python -m strategy_assistant analyze examples/long-call.json
make serve
# In another terminal
curl -sS -H 'Content-Type: application/json' --data-binary @examples/spread.json http://127.0.0.1:8000/v1/scenarios
```

Each clause takes `long|short N lot(s) NIFTY STRIKE call|put expiring YYYY-MM-DD`. Aliases CE and PE work. Join up to twelve clauses with “and” or a semicolon. The parser consumes the whole request and requires a single expiry. Structured callers can use [the typed example](examples/long-call.json). API schemas are available at `/openapi.json`.

```mermaid
flowchart LR
    R[English or JSON] --> V[Validate strategy]
    F[Synthetic snapshot] --> I[Resolve listed instruments]
    V --> I
    I --> P[Payoff, Greeks and margin]
    P --> A[CLI or JSON API]
    P --> H[Offline report and chart]
```

## Before expiry

The [early-exit example](examples/early-exit.json) moves the clock forward three days and assumes an index level of 25,100. The call spread then shows a ₹267.00 mark-to-model gain. Applying the fixture bid and ask to 50 units of each leg gives a ₹204.50 hypothetical closing gain. Both include the same round-trip fees. If the position exceeds the available depth, the result shows the remaining units and leaves full-close P&L unknown.

## Scope

The fixture clock makes research repeatable on any date. All monetary inputs and outputs use integer paise. Greeks use explicitly labeled INR sensitivities. Only fixture mode is supported. The assistant has no brokerage connection, advice engine, execution route or external language model. Broker entitlements, live quotes, statutory charges and exchange margin requirements are unverified.

See [architecture](docs/architecture.md), [model assumptions](docs/assumptions.md), [operations](docs/runbook.md) and [implementation milestones](plan.md).
