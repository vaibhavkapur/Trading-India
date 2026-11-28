# Indian Brokerage OMS

A local paper order desk for NSE and BSE cash-equity fixtures. The Go service journals each order decision, queues broker commands transactionally, and rebuilds its blotter from the journal. Operators can submit limit orders, inspect fills, amend or cancel working orders, and resolve uncertain outcomes with synthetic broker evidence.

## Quickstart

From this directory, use Go 1.25 or newer, a C compiler with CGO enabled, Make, Python 3.8+ and Node.js. The Go SQL drivers and React browser bundles ship with the project.

```sh
make setup
make ci
make serve-demo
```

Open the [local order desk](http://127.0.0.1:8094). The demo starts with five paper orders. Select **ORD-101** to see how a five-unit fill survived cancellation. Under **Reconciliation**, select **ORD-104**, choose **Record evidence**, and submit an open snapshot with zero executed units to resolve its pending placement. Each `serve-demo` invocation gets a fresh temporary database. Use `make serve` for a persistent desk.

```text
React order desk / v1 API
          │
          ▼
validate instrument, product, request ID and expected version
          │
          ▼
SQL transaction ── journal + order view + command outbox
                                              │
                                   claim once and commit
                                              ▼
                                       fixture gateway
                                              │
                                sequenced broker evidence
                                              ▼
                            journal + order view + reconciliation
```

## Fixture results

`make demo` prints the full lifecycle. `make report` writes a machine-readable result to `build/report.json`. The committed example includes all 24 steps, quantities, outstanding requests and acceptance checks. [Validation report](examples/validation-report.json)

- A BSE buy for 20 units at 12,500 paise (₹125.00) fills five units. An execution redelivery leaves five confirmed. Cancellation closes the remaining 15 units.
- A second order receives a complete 20-unit execution while its cancel is queued. The worker retires the cancel.
- An amendment raises a third order to 30 units at ₹125.10. Ten units later execute at ₹125.00.
- A synthetic Upstox sandbox-shaped acknowledgement supplies a broker order ID. An uncertain update puts the order in the operator queue with an unknown cumulative quantity.
- A rejected order, an off-lot quantity and an off-tick price exercise failure paths. Replaying the journal reconstructs identical order views.

## Storage and scope

SQLite with WAL and full synchronous commits powers the standalone demo. Set `OMS_POSTGRES_URL` to a dedicated PostgreSQL database for the same API, journal, and worker. Both stores run the same SQL transaction and state-machine code. The default session is the synthetic exchange day **27 November 2026**, with two venue-specific instruments, delivery products and synthetic Upstox and Zerodha mappings. Derivatives, real feeds, broker credentials, and remote order execution are outside the implemented MVP. External sandbox connectivity and entitlements are unverified.

## Paper baskets

Submit up to 16 uniquely named legs to `POST /api/v1/baskets`. The response associates each admitted leg with an order ID and records the reason for any invalid leg. Each admitted order can fill, be rejected or be canceled independently. Repeating the same basket ID and payload returns the original admission decisions. [Two-leg request](examples/basket.json)

## Verification and operation

- `make lint`, `make test`, `make integration-test` and `make security` run formatting, static checks, domain and API scenarios, race detection, a pinned advisory check and secret scanning.
- `make postgres-test` runs the lifecycle, optimistic concurrency and replay on a configured PostgreSQL database. See the runbook for `OMS_TEST_POSTGRES_URL`.
- `make benchmark` repeats the fixture workload in 20 independent databases and writes timings to `build/benchmark.json`. [Measured baseline](examples/benchmark.json)
- `make verify` compares persisted order views with journal replay. `make rebuild` replaces the projections inside one transaction.

Read the [architecture and API](docs/architecture.md), [operator runbook](docs/runbook.md), [dated assumptions and sources](docs/assumptions.md), and [implementation plan](plan.md).
