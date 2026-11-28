# Indian Market Data Aggregator

Replay a synthetic NSE/BSE cash-equity session and consume normalized quotes from Zerodha, Groww, Upstox and Dhan. Each event identifies its source, listing, receive time and price in integer INR paise. An absent exchange timestamp, sequence or order book stays null.

## Quickstart

Use Go 1.27.4, Make and Python 3. The build uses the Go standard library. The fixture session runs offline and needs no account or services.

```sh
make setup
make demo       # JSON snapshots, per-source health and failure diagnostics
make stream     # one accepted MarketEvent per line, in delivery order
make report     # writes out/validation.json, including two load runs
make ci         # format, vet, dependency/security and secret checks, tests, report
```

```text
Generated broker frames → four decoders → effective-dated instrument map
                                                  ↓
Mock gateway → authorized subscription → bounded queue → quality monitor
                                                            ├─ private NDJSON consumer
                                                            └─ per-source snapshots
```

## Read the demo

At 09:15 IST on the fixture date, Kite quotes the synthetic NSE listing at ₹125.00 bid for 10 shares and ₹125.10 ask for 20. Groww reports a last trade of ₹125.10 on that listing. Dhan reports ₹125.25 on the BSE listing. The report keeps each source and listing distinct.

The example deliberately finishes with **degraded** health. A two-event queue drops one Upstox update. A disconnect and duplicate reconnect notification produce exactly one replacement subscription. A later Upstox tick reaches the consumer. A truncated Kite packet enters the redacted quarantine, and a late Groww tick leaves the newer snapshot in place. Dhan's last trade is 5.1 seconds old at the end of the session even though its message arrived only 35 ms earlier. [Example validation report](examples/validation.json)

The MVP implements all five fixture milestones, including permissions, retries, freshness, snapshots, private retention and deterministic replay. Broker authentication and WebSocket sessions run against local mocks. Account entitlements, live connectivity and real-data retention rights are unverified. Partitioned storage, distributed streaming, per-source quality scoring and derivatives remain future work.

See the [architecture](docs/architecture.md), [provider formats and assumptions](docs/assumptions.md), and [runbook](docs/runbook.md).
