# Architecture

```text
Probe scheduler → rate-limited broker clients → timestamp collector → histograms → comparison report
```

This document explains how each stage is built and why. Operating instructions are in [runbook.md](runbook.md); what was checked against broker documentation is in [assumptions.md](assumptions.md).

## Packages

| Package | Responsibility |
| --- | --- |
| `internal/domain` | Contracts and their validation: `ProbePlan`, `Sample`, `RunMetadata`, `PercentileSummary`, the consumed `InstrumentRef` and `AuthSession`, error codes. No I/O. |
| `internal/config` | Loads a run configuration and everything it refers to; rejects what can be rejected before a request is sent. |
| `internal/adapters/brokers` | One adapter per broker: builds the request for an operation, parses and classifies the response. No I/O. Also the capability matrix. |
| `internal/adapters/fixture` | The mock broker, its fault scripts, and two ways to reach it: an in-memory transport on a virtual clock, and TLS plus websocket servers on 127.0.0.1. |
| `internal/adapters/live` | The gated environment for real broker hosts. |
| `internal/probe` | Sends one request and produces one `Sample`; traces connection phases; holds the read-only guard and the stream client. |
| `internal/ratelimit` | Sliding-window limiter with several budgets at once. |
| `internal/engine` | The schedule, the REST loop and the stream loop. |
| `internal/stats` | HDR histograms, quantile confidence intervals, Wilson intervals, paired differences. |
| `internal/report` | Builds the summary, renders Markdown, compares two runs. |
| `internal/store` | Writes and reads a run directory atomically; refuses to store credentials. |
| `internal/obs` | Prometheus metrics and redacting structured logs. |
| `internal/acceptance` | The required scenarios as executable checks; produces the validation report. |
| `internal/clock` | Real and virtual clocks behind one interface. |

The engine depends on an `Environment` interface (base URL, transport, tick source, credential). Fixture and live environments implement it, so the scheduler, limiter, probe, adapters and statistics that run in tests are the same code that would run against a broker. Only the transport differs.

## Contracts

Every document carries a schema version and is rejected when the version is unknown.

| Contract | Schema | Notes |
| --- | --- | --- |
| `ProbePlan` | `probe_plan/v1` | `endpoint` (operation), `rate` (`max_requests` per `per`), `window` (`duration`, `warmup`), `phase`, `timeout`, `connection` (`reuse` or `fresh`), `stream`. |
| `Sample` | `sample/v1` | `start_ns`, `end_ns`, `intended_ns` (monotonic, relative to the run start), `observed_at_unix_ns`, `source_ts_unix_ns` (nullable), `source_ts_kind`, `status`, `http_status`, `phases`. Held in memory only. |
| `RunMetadata` | `run_metadata/v1` | Mode, transport, seed, configuration digest, start and finish in UTC plus the Asia/Kolkata rendering, tool and machine, clock quality, plans, instrument. |
| `PercentileSummary` | `percentile_summary/v1` | Count, min, max, mean, p50/p95/p99 each with a confidence interval and a reliability flag. Every value is nullable. |
| Run configuration | `run_config/v1` | See `fixtures/runs/`. |
| Stored summary | `benchmark_report/v1` | `summary.json`. |
| Run comparison | `run_comparison/v1` | Output of `brokerbench compare`. |
| Fault script | `fault_script/v1` | `fixtures/scenarios/`. |
| Validation report | `validation_report/v1` | `reports/validation-report.json`. |
| Capability matrix | `capability_matrix/v1` | `brokerbench capabilities`. |
| Instrument master (consumed) | `instrument_master/v1` | This project's minimal fixture form of what the Instrument Master Service provides. |
| Auth sessions (consumed) | `auth_sessions/v1` | This project's minimal fixture form of what the Authentication Gateway provides. Describes sessions; holds no token. |

The field lists are pinned in `tests/contract/testdata/contract-shapes.golden.json`; a change fails the contract test until it is made deliberately.

Durations in JSON are strings with a unit (`"250ms"`); bare numbers are rejected. Times are stored in UTC. The only price-like field, the tick size, is an integer number of paise.

### Error codes

`INVALID_INPUT`, `UNSUPPORTED_SCHEMA_VERSION`, `UNSUPPORTED_CAPABILITY`, `MISSING_CAPABILITY`, `UNVERIFIED_CAPABILITY`, `STALE_INPUT`, `PERMISSION_DENIED`, `SOURCE_UNAVAILABLE`, `RATE_BUDGET_EXCEEDED`, `WRITE_BLOCKED`, `HOST_NOT_ALLOWED`, `RUN_EXISTS`, `INTERNAL`. Each error names the field it concerns.

### Sample status

`ok`, `no_data`, `rate_limited`, `auth_error`, `permission_denied`, `client_error`, `server_error`, `timeout`, `network_error`, `malformed_response`, `canceled`. A response is `ok` only if it parsed and contained the requested instrument.

## M1: equivalent workloads, windows, clock quality

**Equivalence.** Brokers are compared on operations, never on raw endpoints. `quote_ltp` is the cheapest last-price read; `quote_full` is the full quote for one instrument. Each adapter maps both to the broker's endpoint and the report lists the mapping, with its verification status, at the top of every plan section.

**Pairing.** Slot `k` of a plan is due at `phase + k × interval`. Within a slot, broker `i` starts `rank × stagger` later, where `rank` is that broker's position in a permutation derived from the seed, the plan and `k`. No broker is always first, and the order is reproducible. The total spread must stay below half the interval. Statistics that compare brokers use only slots in which both succeeded.

**Windows.** A plan has a warm-up and a measurement window. Warm-up requests are sent and counted in coverage as sent, but excluded from every statistic. Its purpose is to move connection setup out of the measurement for `reuse` plans.

**Open loop.** The schedule does not wait for responses. A slot that cannot start within a quarter of the interval after its due time is skipped with reason `overrun`. Other skip reasons are `backoff` (inside a rate-limit backoff), `halted` (the broker failed closed) and `canceled`. Every scheduled slot is therefore either a sample or a counted skip, and coverage is OK ÷ scheduled.

**Clock quality.** Durations use the monotonic clock and need no synchronisation. Ages compare the local wall clock with the source's clock and are only as good as the offset between them. `RunMetadata.clock` records the monotonic source with its measured granularity and read overhead, how the wall clock is known to be synchronised (`same_clock` for fixtures, `operator_declared` or `unknown` for live), the offset bound, and the required bound from the configuration. When the bound is unknown or too large the report carries `CLOCK_NOT_COMPARABLE`: every absolute age then includes an unknown offset. The difference between two brokers' ages within one run is not affected by the local offset, because both share it, but it still contains any offset between the two brokers' own clocks.

## M2: phases, and quote age apart from round-trip time

`probe.HTTP` wraps each request in an `httptrace.ClientTrace` and records DNS, connect, TLS and time to first byte from the monotonic clock. A phase that did not happen is `null`: a kept-alive connection has no connect or TLS time, and an IP literal has no DNS time. `connection: fresh` disables keep-alive so that every request performs a handshake and the phases are measured each time; the baseline pairs a `reuse` plan with a `fresh` one for that reason.

Round-trip time runs from just before the request is handed to the HTTP client until the body has been read. It summarises successful requests only.

Quote age is `observed_at − source_ts`. It is a different quantity: it includes how old the data already was at the source and the offset between two clocks. It is reported in its own table and never added to or subtracted from latency. Three rules protect it:

1. No timestamp, no age. The response is counted as missing (or invalid when it does not parse or is implausible) and contributes nothing.
2. A negative age is kept out of the histogram and counted as `excluded_negative`, not clamped to zero.
3. Ages are compared between two brokers only when their timestamps have the same kind (`quote_time` or `last_trade_time`) and the same resolution. In the shipped fixtures no pair qualifies, and the report says so for each of the six pairs.

## M3: stream reconnects and mock faults

The stream loop holds one connection per broker. A connection is lost when it closes or when no tick arrives for `stale_after`. Each loss opens an outage, which records its cause, the last tick before it, the number of reconnect attempts and the first tick after it. **Recovery** is detection to first tick; **blackout** is last tick to first tick. An outage still open when the window ends has neither; it is counted as unrecovered. A reconnect that delivers nothing belongs to the outage already open.

Reconnects are controlled: each attempt takes a grant from a 1-per-second limiter, failures back off exponentially between `backoff_initial` and `backoff_max`, and an authentication failure halts the broker.

The fixture feed is this project's own JSON-over-websocket protocol. It exercises the reconnect logic, not any broker's wire format.

Fault scripts (`fixtures/scenarios/*.json`) attach time-bounded faults to a broker:

| REST | Stream |
| --- | --- |
| `extra_latency`, `rate_limited`, `auth_error`, `permission_denied`, `server_error`, `omit_source_ts`, `bad_source_ts`, `malformed_body`, `no_data`, `hang`, `connection_reset` | `drop`, `stall`, `reject_handshake`, plus `omit_source_ts` for the whole feed |

The mock renders each broker's documented response and error shapes, so the adapters parse in tests what they would parse live. It validates requests the way a broker would (method, path, credential, instrument) and enforces the documented rate budgets itself.

## M4: paired runs within budgets, redacted summaries

Budgets belong to **rate groups**: endpoints that share a limit share a limiter (for example both Zerodha quote endpoints). Three independent mechanisms keep a run inside them:

1. **Preflight.** The planned send times of every plan in a group are generated and counted against the enforced budgets. A schedule that does not fit is rejected with `RATE_BUDGET_EXCEEDED` and nothing is sent.
2. **Limiter.** Each documented budget of N per W is enforced as N per W ÷ `max_budget_utilization` (0.5 by default), alongside the documented budget itself. The margin absorbs the difference between when a request is sent and when it arrives.
3. **Audit.** In fixture runs the mock counts arrivals against the documented budgets independently and would answer 429. The acceptance check requires zero violations and that grants equal arrivals.

Reactions to errors:

- `rate_limited`: honour `Retry-After` when present, otherwise back off exponentially; slots in the backoff are skipped.
- `auth_error` or `permission_denied`: after `auth_halt_after` consecutive ones the broker is halted for the rest of the run. Other brokers continue.
- A refusal by a safety boundary (`WRITE_BLOCKED`, `HOST_NOT_ALLOWED`, request cap) aborts the whole run.

**Redaction.** Only aggregates are stored. `store.Save` writes into a temporary directory and renames it, never overwrites a run unless asked, and scans every file for the credential values in use, refusing to write on a match. Metrics labels are limited to broker, plan, operation, status and similar low-cardinality names.

## M5: percentiles, error rate, coverage, confidence

- **Percentiles** use the nearest-rank definition on an HDR histogram with three significant figures; min and max are exact.
- **Confidence intervals** for quantiles are distribution-free order-statistic intervals at 95%.
- **Reliability.** A quantile is flagged unreliable when fewer than five samples lie beyond it: p50 needs 10 samples, p95 needs 100, p99 needs 500. Unreliable values are still shown, marked †.
- **Error rate** is failures ÷ requests sent in the window, with a Wilson interval. 429 and authentication errors are reported in their own columns as well as in the status breakdown.
- **Coverage** is successes ÷ scheduled slots, with every skip reason counted.
- **Broker comparison** uses the median of within-slot differences. One broker is called lower only if the interval of that median excludes zero and there are enough pairs.
- **Run comparison** (`brokerbench compare`) reports the change in each quantile and calls it an increase or decrease only when the two intervals do not overlap. It first lists how the two runs differ in mode, transport, plans, instrument, scenario, tool and clock quality.

**Caveats** are attached to the summary by code, so a reader cannot miss them: `FIXTURE_DATA`, `SIMULATED_TIME`, `UNVERIFIED_ENDPOINT`, `CLOCK_NOT_COMPARABLE`, `RUN_INCOMPLETE`, `OUTSIDE_CASH_SESSION`, `BROKER_HALTED`, `LOW_COVERAGE` (below 95%), `UNRELIABLE_QUANTILE`, `SOURCE_TIMESTAMP_MISSING`, `UNRECOVERED_OUTAGE`, `RATE_BUDGET_EXCEEDED`.

## Two fixture transports

| | `simulated` | `loopback` |
| --- | --- | --- |
| Clock | Virtual; a 44-minute run takes well under a second | Real |
| Network | None; an in-memory `RoundTripper` calls the mock | TLS and websocket on 127.0.0.1 |
| Result | Byte-identical on every run with the same configuration | Varies with the machine |
| Shows | Scheduling, limiting, classification, statistics | The same, plus real handshakes, sockets and timers |
| Used by | `make test`, `make demo` | `make integration-test`, part of `make report` |

The simulated transport is what makes the scenarios exact: a scripted 100 ms delay appears as 100 ms. The loopback transport shows that the result survives a real network stack.

## Safety boundaries

1. **Mode agreement.** `TRADING_MODE` (default `fixture`) and the configuration's `mode` must be equal. A live configuration does not run because an environment variable was forgotten, and a live environment does not upgrade a fixture configuration.
2. **Capability check.** Live use requires an endpoint and a rate budget that were verified against documentation. Streams are unsupported live.
3. **Consent and cap.** The live environment needs the consent statement and a positive request cap per broker; the transport refuses the request after the cap.
4. **Read-only guard.** Every request, in every mode, passes a `RoundTripper` that allows only the exact scheme and host of the broker and only the `METHOD /path` pairs of its two quote endpoints. Redirects are not followed.
5. **Credentials.** Read from the environment only; held in a type whose every formatting path prints `[REDACTED]`; never logged or stored.

## Observability

- **Metrics** (`metrics.prom`, and `/metrics` during a run with `--metrics-addr`): `brokerbench_requests_total`, `brokerbench_request_duration_seconds`, `brokerbench_quote_age_seconds`, `brokerbench_source_timestamp_missing_total`, `brokerbench_slots_skipped_total`, `brokerbench_stream_ticks_total`, `brokerbench_tick_age_seconds`, `brokerbench_stream_connects_total`, `brokerbench_stream_outages_total`, `brokerbench_run_info`. The Prometheus histograms have coarse buckets for live viewing; reported percentiles come from the HDR histograms.
- **Health**: `/healthz` on the same address.
- **Logs**: JSON on standard error. Every failed request, backoff and halt is logged with a correlation ID of the form `run/plan/broker/slot`, its status class and the broker's error code. Attribute names that look like credentials are redacted whatever their value.
- **Incomplete results**: an interrupted run is stored with `complete: false` and `RUN_INCOMPLETE`.

## Dependencies

Three direct ones, pinned in `go.mod` and listed with licenses in `scripts/allowed-modules.txt`: `HdrHistogram/hdrhistogram-go` (histograms), `prometheus/client_golang` (metrics), `coder/websocket` (stream client and mock feed). No message broker, database or orchestration is used; a run is one process and a directory of files.
