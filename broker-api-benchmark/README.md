# Broker API Performance Benchmark

`brokerbench` measures three things about a broker's read-only market-data API, the same way for every broker:

- **latency** of equivalent REST read endpoints (round trip, time to first byte, and DNS / connect / TLS where they happen),
- **freshness** of the data (receive time minus the broker's own timestamp), kept apart from latency,
- **recovery** of a tick stream after it drops or stalls.

It covers Zerodha, Groww, Upstox and Dhan. It places no orders and has no code path that could.

> **Status: fixture-verified only.** Every number in this repository was produced against a synthetic mock broker on this machine. **No request has been sent to any broker.** The reports show that the tool measures correctly; they say nothing about how any broker performs. Dhan's endpoints are additionally unverified against its documentation and cannot be used live. See [what is and is not implemented](#implemented-and-not-implemented).

## Quickstart

Needs Go 1.27.4 or later (the `go` command fetches it if yours is older) and `make`.

```sh
make setup             # once: download and verify the pinned modules (the only step that uses the network)
make test              # unit, contract and scenario tests, race detector on
make demo              # five deterministic fixture runs and a comparison, into reports/demo/
make report            # validation report, capability matrix, assumptions and benchmarks, into reports/
```

`make demo` ends by printing the line that shows a 100 ms delay, injected into one mock broker, being found:

```text
| rest-full | groww | rtt | p50 | 520 | 520 | 40.0 ms | 140 ms | 100 ms | +249.9% | increase |
```

Other targets: `make lint`, `make integration-test` (real TLS and websocket sockets on 127.0.0.1, about 40 s), `make bench`, `make ci` (everything, offline), `make vuln` (needs network).

To run one configuration yourself:

```sh
./bin/brokerbench run --config examples/quick-fixture-run.json            # report on standard output
./bin/brokerbench run --config fixtures/runs/faults.json --out runs       # stored under runs/faults/
./bin/brokerbench compare --baseline reports/demo/baseline --candidate reports/demo/delay-100ms
./bin/brokerbench capabilities                                            # what each broker supports, and where it was checked
```

## How it works

```mermaid
flowchart LR
    cfg[Run configuration<br/>plans, brokers, seed] --> val[Validation and<br/>budget preflight]
    im[(Instrument master<br/>fixture contract)] --> val
    as[(Auth sessions<br/>fixture contract)] --> val
    val --> sched[Paired open-loop<br/>scheduler]
    sched --> rl[Rate limiter<br/>per broker rate group]
    rl --> guard[Read-only guard<br/>host and path allowlist]
    guard --> env{Environment}
    env -->|simulated| sim[Mock broker<br/>virtual clock]
    env -->|loopback| lo[Mock broker<br/>TLS + websocket on 127.0.0.1]
    env -.->|live_read_only<br/>opt-in, never exercised| live[Broker REST API]
    sim --> ts[Timestamp collector<br/>samples and ticks]
    lo --> ts
    live -.-> ts
    ts --> hist[HDR histograms<br/>paired differences]
    hist --> rep[Redacted summary<br/>summary.json, report.md]
    ts --> prom[Prometheus metrics<br/>metrics.prom, /metrics]
```

A **plan** names a broker-neutral operation (`quote_ltp`, `quote_full` or `ws_ticks`), a rate and an observation window. Each broker adapter maps the operation to its own documented endpoint. The scheduler divides the window into slots and probes every broker once per slot, a fraction of a second apart and in an order reshuffled for every slot, so brokers are compared on observations of the same moment.

Three properties shape the results:

- **Open loop, no retries.** A request goes out when its slot is due. If it cannot start within a quarter of the interval it is skipped and counted, never sent late. A failed request is a failed sample, not a longer successful one.
- **Budgets are enforced twice and checked once more.** The schedule is checked against the rate budgets before anything is sent; the limiter enforces every documented budget of N per W as N per W/0.5 by default; and the mock broker keeps its own independent count of what arrived.
- **Unknown is never zero.** A response without a timestamp has no age. A reused connection has no handshake time. A stream that never recovered has no recovery time. These are `null` in JSON and `n/a` in reports.

More in [docs/architecture.md](docs/architecture.md).

## What a run produces

| File | Content |
| --- | --- |
| `summary.json` | The machine-readable record (`benchmark_report/v1`): run metadata, clock quality, per-broker coverage, error classes, p50/p95/p99 with confidence intervals, paired comparisons, rate usage, caveats and assumptions. |
| `report.md` | The same, for reading. |
| `metrics.prom` | Prometheus text snapshot at the end of the run. |

Stored files hold aggregates only. Individual samples, response bodies, request headers and credentials are never written, and the store refuses to write a file that contains a credential value.

`reports/` in this repository was generated by `make report` on the machine named in each file:

| File | Content |
| --- | --- |
| [reports/validation-report.md](reports/validation-report.md) | The eleven acceptance checks with their evidence, and the statement that live broker tests were not performed. |
| [reports/demo/](reports/demo/) | The five demo runs and the baseline-versus-delay comparison. |
| [reports/capabilities.json](reports/capabilities.json) | Endpoints, rate budgets, timestamp semantics and their verification status per broker. |
| [reports/assumptions.json](reports/assumptions.json) | Caveats and assumptions of the baseline run. |
| [reports/benchmarks.txt](reports/benchmarks.txt) | Benchmarks of the tool itself. |

## Required scenarios

Each is an automated check in `internal/acceptance`, run by `make test` (`tests/scenarios`) and written into the validation report by `make report`. `tests/scenarios` also breaks each fixture in turn and confirms that the matching check then fails.

| Scenario | Check | Evidence (fixture) |
| --- | --- | --- |
| A synthetic 100 ms delay is detected within tolerance | `delay-100ms-detected`, `loopback-delay-100ms-within-tolerance` | Simulated: p50 and p95 move by 100 ms ± 1 ms for the delayed broker and by 0 for the others. Real sockets on 127.0.0.1: p50 moves by 100 ms ± 25 ms. |
| Throttling never exceeds configured limits | `throttle-within-budget` | Client grants equal mock arrivals in every run; 0 budget violations counted by the mocks; a plan over budget is rejected before it starts. |
| A missing source timestamp is not fabricated | `missing-timestamp-not-fabricated` | With every timestamp removed, quote age has n = 0 and p50 `null` while round-trip time still has n = 120. |
| 429 and auth errors are classified separately | `rate-limit-and-auth-classified-separately` | 429 leads to `rate_limited` and a backoff; 401 leads to `auth_error` and a halt of that broker after three in a row. |
| The report compares equivalent endpoints and records sample sizes | `equivalent-endpoints-and-sample-sizes` | Every table carries n; brokers are compared slot by slot; quote ages are compared only between brokers whose timestamps mean the same thing. |

## Implemented and not implemented

**Implemented and verified against fixtures**

- Paired, rate-limited, open-loop scheduling of REST plans, with seeded ordering.
- REST adapters for the four brokers: request building, response parsing, error classification, `Retry-After`.
- Round-trip time, time to first byte and DNS / connect / TLS phases through `net/http/httptrace`.
- Quote age, kept separate from latency, with the kind and resolution of each broker's timestamp recorded.
- A tick-stream client with staleness detection, bounded exponential backoff and outage accounting.
- Fault injection in the mock: added latency, 429, 401/403, 5xx, hangs, malformed bodies, missing and invalid timestamps, stream drops, stalls and refused reconnects.
- HDR histograms, nearest-rank percentiles with order-statistic confidence intervals, Wilson intervals for error rates, paired median differences, reliability flags for small samples.
- Redacted storage, run-to-run comparison, Prometheus metrics, structured logs with redaction.
- A read-only guard: exact host, allowlisted `METHOD /path`, no redirects.
- Offline CI: format, vet, staticcheck, secret scan, dependency allowlist, tests.

**Implemented, never exercised**

- `live_read_only` mode for REST quotes of Zerodha, Upstox and Groww. Its gates are tested; no request has left this machine. Treat every broker-facing detail as unverified until someone with API entitlement runs it. See [docs/runbook.md](docs/runbook.md#live-read-only-runs).
- The Prometheus and Grafana stack in `deploy/`. The dashboard's queries are tested against the exported metrics; the containers were never started.

**Not implemented**

- Live websocket feeds. The brokers' streams are binary or SDK-based protocols and no decoder is written. `ws_ticks` runs only against the fixture feed, which is this project's own JSON protocol, so stream results describe the reconnect logic, not any broker's stream.
- Dhan in live mode: its documentation could not be retrieved, so its endpoints are marked unverified and refused.
- Adapters to the real Broker Authentication Gateway and Instrument Master Service. Their contracts are consumed as local fixture files in this project's own minimal schema.
- Sandbox and paper modes (rejected with `UNSUPPORTED_CAPABILITY`), F&O instruments, BSE, exchange holidays, geographic comparison.
- Reuse of `Trading-High-Frequency/projects/09-latency-performance-lab`. Nothing was taken from it; see [docs/assumptions.md](docs/assumptions.md#existing-code-not-reused).

## Safety

- `TRADING_MODE` defaults to `fixture`. In that mode a simulated run uses an in-memory transport and opens no socket, and a loopback run connects only to mock brokers on `127.0.0.1`.
- Live access needs all of: `TRADING_MODE=live_read_only`, the same mode in the configuration, a consent statement in the environment, a per-broker request cap, verified endpoints, and credentials supplied through the environment. Any one missing refuses the run.
- A broker that answers with an authentication error is not asked again: the run halts that broker after a configurable number of consecutive failures (1 in the live example).
- Credentials are a type that prints as `[REDACTED]`; they exist only in request headers.

## Repository layout

```text
cmd/brokerbench/        command-line interface
internal/domain/        contracts: ProbePlan, Sample, RunMetadata, PercentileSummary, error codes
internal/adapters/      brokers (endpoint mapping), fixture (mock, simulated and loopback), live (gated)
internal/engine/        scheduler, REST and stream loops
internal/probe/         HTTP probe, phase tracing, read-only guard, stream client
internal/ratelimit/     sliding-window limiter
internal/stats/         histograms, quantile intervals, paired differences
internal/report/        summary, Markdown, run comparison
internal/acceptance/    the required scenarios as executable checks
internal/{config,store,obs,clock,app,testkit}/
tests/                  contract, scenarios, integration (tag `integration`), perf
fixtures/               synthetic contracts, fault scenarios and run configurations
examples/               a small fixture run and a live read-only template
deploy/                 optional Prometheus and Grafana (unverified)
scripts/                offline secret scan and dependency check
docs/                   architecture, runbook, assumptions
reports/                generated validation evidence
```

## Limits

Results from fixtures are not evidence about brokers, and nothing here is investment advice. A real comparison would also depend on the network path, the time of day, the account's entitlements and how well the local clock is synchronised; the report records what it knows about each and flags what it does not.
