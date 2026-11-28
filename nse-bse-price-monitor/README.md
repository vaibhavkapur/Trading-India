# NSE–BSE price discrepancy monitor

Replay synthetic cash-equity quotes and measure the spread available at the displayed bid and ask on two venues. The report shows both directions, the number of shares quoted, modeled fees, quote age and feasibility flags. It runs locally with the Go standard library.

```text
quote stream → dated ISIN and series mapping → fresh, aligned books
            → buy ask / sell bid → size and fees → private JSON report
```

## Quickstart

From this directory, use Go 1.27.4, Make, and Python 3.9+ for verification. With these installed, all targets run offline.

```sh
make demo              # print the fixture research report
make report            # write out/report.json
make metrics           # write out/monitor.prom in Prometheus text format
make ci                # format, vet, tests, CLI integration, audits and exports
```

The supplied replay contains 12 updates for one synthetic security. Four aligned snapshots yield eight directional observations. Two have positive estimated net spreads. They are successive observations of the same direction, spanning 30 ms. The report status is `partial` because the feed also includes deliberate exclusions.

## Read one observation

In quotes `q01` and `q02`, NSE displays 60 shares at an ask of ₹100.00 and BSE displays 40 at a bid of ₹100.05. The 100-share target is capped at 40 shares. Gross is ₹2.00. At the synthetic rate of five basis points on each leg, buy fees are ₹2.00 and sell fees round up to ₹2.01. **Estimated net is −₹2.01.** BSE fixture inventory covers only 20 shares, so the observation also carries inventory and short-sale limitations.

The final two quotes show different last-traded prices with negative gross spreads in both directions. The replay also exercises crossed quotes, stale and unaligned books, mismatched ISIN, a different series, and missing top-of-book data.

## Scope

The monitor implements replay, exact instrument matching, gross and net calculations, feasibility flags, job diagnostics, and distributions of displayed size and observed positive spans. Inputs are private synthetic fixtures. Broker connectivity, exchange-session calendars, production fee schedules, WebSocket ingestion, ClickHouse storage and trade execution are outside the implemented scope. Prometheus output is a local textfile.

See the [architecture](docs/architecture.md), [assumptions and source review](docs/assumptions.md), [runbook](docs/runbook.md), and [validation record](docs/validation.json).
