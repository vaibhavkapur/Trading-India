# Indian Options Intelligence Platform

Explore a synthetic NSE NIFTY option chain by expiry and strike. The dashboard shows two-sided quotes, open interest and its five-minute change, model and vendor Greeks, quote quality, and the expiry P&L of a selected contract. It opens directly from disk. The same analytics power a loopback HTTP API.

## Quickstart

From this directory, with Python 3.9+ and Make installed, run:

```sh
make setup demo
```

Open the generated `build/dashboard.html` file in your browser. Select an expiry, switch between **Market**, **Greeks** and **Quality**, then select a contract to inspect its payoff and provenance. The quality alerts at the bottom jump to the affected contracts. The dashboard embeds its assets and data.

To serve the dashboard and JSON API locally:

```sh
make serve
# In another terminal
curl http://127.0.0.1:8765/api/v1/chain
curl 'http://127.0.0.1:8765/api/v1/payoff?contract_id=OPT:NIFTY:20261201:C:24500.0000&settlement=24800'
```

The payoff example returns **₹3,513.50**. At ₹24,800 settlement the ₹24,500 call pays ₹300 per unit. Subtract the ₹229.73 midpoint and multiply by its historical 50-unit lot. Fees, slippage and funding are excluded.

## Replay results

At **11:00 IST on 26 November 2026**, the fixture contains 22 contracts across two open expiries and one expired series. Sixteen contracts have model estimates. The 1 December ₹24,500 call has 1,577 open contracts, down 25 from the comparable 10:55 snapshot. Its fitted IV is 19.00024% and its separately supplied vendor IV is 19.15%.

At the ₹24,600 strike, the quoted call-minus-put interval is ₹–78.41 to ₹–78.01. The theoretical value is ₹–83.209613, ₹4.799613 outside the interval. The model flags the pair. The replay also exercises a stale bid/ask, a missing bid, a crossed market, an out-of-bounds premium, missing OI and two expired contracts.

```text
Versioned fixture + listing-date lot history
                 ↓
      Normalized contracts and clocks
                 ↓
   Quote checks → IV, Greeks, parity, OI deltas
                 ↓
  HTML dashboard · read-only JSON API · JSON report
```

## Verification and scope

- `make test integration-test` runs the contract, numerical, scenario and HTTP suites offline.
- `make report` exports the [validation report](reports/validation.json) with the chain, parity intervals, local alerts, ATM term structure, expiry payoffs, assumptions, environment and numerical errors.
- `make setup-tools` provisions the pinned development linter. `make ci` runs setup, lint, formatting checks, tests, demo, report and offline security checks. A preinstalled pinned executable can be supplied with `RUFF=/path/to/ruff`.
- The runtime uses Python’s standard library and plain browser JavaScript. NIFTY is the implemented universe. Bank Nifty, live feeds, account-level entitlements and licensed data retention remain unverified. The provider inventory is available at `/api/v1/capabilities`. Private quality alerts are computed locally on replay and displayed in the dashboard.

[Architecture and API](docs/architecture.md) · [Model assumptions and source checks](docs/assumptions.md) · [Runbook](docs/runbook.md) · [Implementation plan](plan.md)

