# Indian Multi-Broker MCP Gateway

Query holdings, available cash, quotes and net positions across explicitly granted accounts in one MCP request. The default demo uses two synthetic Indian cash-equity accounts. It runs locally through the official Python MCP SDK over stdio.

## Quickstart

From the project directory on macOS or Linux, run the following with Make and Python 3 available. Setup uses uv to install the locked Python 3.12 environment. The first setup needs package access or a populated uv cache.

```sh
make setup
make demo
make ci
```

The demo starts a server, initializes an MCP client, pings it, discovers the four read tools and calls each across both accounts. It also shows the denial returned for an ungranted account. The synthetic Zerodha account holds 12 shares of FIXALPHA at an average price of ₹101.25. The Upstox account holds five shares of FIXBETA with an unknown cost basis. Its quote capability is unavailable in this fixture, so the quotes response includes the Zerodha price of ₹103.05 and an Upstox result labeled `UNSUPPORTED_CAPABILITY`.

```text
Local MCP client over stdio
  → process identity and tool/account consent
  → concurrent reads from selected providers
  → typed cash-equity fields and provenance per source
```

## Connect a client

Set the MCP server command to the absolute path to this project's `.venv/bin/python`, arguments to `["-m", "gateway.server"]`, and working directory to this project. For clients without a working directory option, set `PYTHONPATH` to the absolute project directory in that server's environment. Use `TRADING_MODE=fixture`. The server reserves stdout for MCP and writes redacted trace events to stderr.

`get_holdings`, `get_funds`, `get_quotes` and `get_positions` accept the following arguments. Each source returns its own snapshot. A client can omit the freshness bound to accept explicitly dated or unknown-age data.

```json
{"schema_version":"query/v1","accounts":["zerodha:demo","upstox:demo"],"max_age_seconds":60}
```

`make report` writes the measured workload, coverage, assumptions and validation results to `build/validation.json`. See the [recorded sample](docs/validation-baseline.json), [architecture](docs/architecture.md), [operator runbook](docs/runbook.md) and [dated provider inventory](docs/assumptions.md).

The optional live adapter supports a single Kite equity-funds GET using an operator-authorized session. Mock transport tests cover this path. Live account access and entitlements remain unverified. Groww and Dhan are inventory entries. Persistent storage, remote multi-user hosting, derivatives, resource templates and cross-client certification are outside this MVP.
