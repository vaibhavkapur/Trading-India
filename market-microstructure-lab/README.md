# Indian Market Microstructure Lab

Replay synthetic NSE/BSE cash-equity quotes locally and measure the displayed spread, midpoint, depth imbalance and arrival rate. Each observation carries its source and window through the report. The demo runs offline with Python 3.9+ and Make.

## Quickstart

From this directory:

```sh
make setup
make demo                 # JSON features and summary on stdout
make test integration-test
make report               # build/analysis.json, sampling.json and benchmark.json
```

The first continuous quote has bids of 70 and 50 shares and asks of 20 and 20 shares. Best bid ₹100.00 and best ask ₹100.05 give a **5-paise spread** and a **₹100.025 midpoint**. Two-level imbalance is (120 − 40) / (120 + 40) = **0.5**, encoded as 500,000 ppm. The next quote omits the ask side. It retains the observed 120 bid shares and emits JSON null for ask shares, spread and imbalance. [Worked input](fixtures/hand-book.v1.json) · [Validation results](examples/validation.v1.json)

```text
Versioned snapshot file → schema and capability checks → receive-time window and session filter
                                                        ↓
                                               per-snapshot features
                                                        ↓
                                         coverage, flags and window statistics
```

## Available analyses

- **Event or sampled quotes** yield observed snapshot rates and signed receive-time gaps. Source gaps and apparent age require source timestamps. The observed update-rate field is available only for event feeds.
- **Price-only or partial books** yield spread and midpoint whenever both valid best prices are present. Each side’s displayed quantity requires all requested levels and sizes on that side. Imbalance requires both totals and a positive denominator.
- **Quality diagnostics** retain excluded auction and closed observations, crossed and stale quotes, sequence gaps, long silence, clock regressions and missing depth. Per-feature counts expose each statistic’s denominator.
- **Seeded experiments** compare every synthetic update with every fifth snapshot over the same interval. The report includes an event-time midpoint response curve at 10, 50 and 250 ms. A separate benchmark measures the in-memory validation and reporting path. [Recorded benchmark](examples/benchmark-baseline.v1.json)

```sh
python3 -m microstructure analyze fixtures/hand-book.v1.json --require depth_imbalance
python3 -m microstructure experiment --count 5000 --seed 25 --stride 5
python3 -m microstructure benchmark --count 5000 --seed 25 --runs 3
```

The implementation uses the Python standard library. A local, explicitly permissioned file adapter also supports private licensed analysis. Broker entitlements, live feeds and private provider schemas are unverified. Aggregate snapshots cannot determine an order’s exchange queue position.

[Contract and architecture](docs/architecture.md) · [Operations and offline CI](docs/runbook.md) · [Assumptions and source checks](docs/assumptions.md)
