# Indian multi-broker trading gateway

A local Go service for delivery limit orders in NSE and BSE cash equities. It validates integer shares and INR paise, journals each intent before dispatch, and exposes a resumable order stream. The default demo runs entirely on synthetic data.

```text
REST client → account, capability and instrument checks → durable intent
                                                            ↓
WebSocket / REST history ← reconciliation ← receipt or acknowledgement ← broker adapter
```

## Quickstart

Use macOS or Linux, Go 1.27.4, Make, a C compiler for the race detector, and Python 3.9+ for offline scans. Run these commands from this directory. Go dependencies and their licenses are vendored.

```sh
make demo
make ci
make report
```

The demo submits ten synthetic shares of FIXCO at ₹123.45 per share. It drops the first acknowledgement, repeats the same request, closes and reopens the journal, and reconciles the broker receipt. The final simulated fill has a notional of ₹1,234.50. The demo also submits an unsupported product and feeds the collector duplicate and late updates. Each scenario has a checked outcome. The JSON report includes the actual dispatch count and a measured 100-order workload. [Example report](reports/validation.json)

## Try the API

Start `make serve` in one terminal. In another, run the following from this directory.

```sh
curl -sS http://127.0.0.1:8080/v1/capabilities
curl -sS -H 'X-Gateway-Version: 1' -H 'Content-Type: application/json' \
  --data-binary @examples/place.json http://127.0.0.1:8080/v1/orders
curl -sS 'http://127.0.0.1:8080/v1/events?after=0'
```

Repeat the POST for the same command result. For the supplied example the order ID is `e68ae35f6240a63ba4deaa2f`. A WebSocket client can connect to `ws://127.0.0.1:8080/v1/stream?after=0` and reconnect with its last received cursor. [REST routes and contracts](docs/architecture.md)

## Broker coverage

- **Fixture and paper** simulate profiles, place, modify, cancel, status and execution reports for Zerodha, Groww, Upstox and Dhan. Each mode has its own journal.
- **Live read-only** admits one fixed profile GET per configured broker. It returns a redacted capability observation. Credentials, consent and broker API entitlement are required.
- **Sandbox** supports Upstox v2 single-order place, modify and cancel against its sandbox host. A missing status endpoint leaves an ambiguous sandbox write unresolved. All other broker operations are rejected locally in this mode.
- **Storage** defaults to a private, single-writer file journal. PostgreSQL uses the same replay contract and enforces one active writer per mode.
- **Adapter SDK** exposes v1 Go types, an adapter interface and conformance checks. The opt-in profile GET provides a controlled read-only contract probe. [Adapter package](adapter/contract.go)

Credentialed broker calls remain unverified. The MVP covers one operator and one opaque account per execution journal. Production order submission, funds operations, derivatives, bulk orders and market-data distribution are outside its scope. [Provider references and assumptions](docs/assumptions.md)

See the [runbook](docs/runbook.md) for mode configuration, PostgreSQL verification, recovery, deletion and troubleshooting. The [implementation plan](plan.md) tracks the verified milestones.
