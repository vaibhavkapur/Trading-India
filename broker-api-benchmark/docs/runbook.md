# Runbook

## Setup

Requirements: `make`, and Go 1.27.4 or later. With an older Go the `go` command downloads the 1.27.4 toolchain during `make setup`; 1.27.1 to 1.27.3 have standard-library vulnerabilities that this program would reach (see [assumptions.md](assumptions.md#dependency-and-vulnerability-checks)).

```sh
make setup     # downloads the pinned modules and tools, verifies them against go.sum, builds bin/brokerbench
```

This is the only step that needs the network. Every other target sets `GOPROXY=off`.

## Modes

| `TRADING_MODE` | Meaning |
| --- | --- |
| unset or `fixture` | Synthetic mock brokers only. The default; what tests, the demo and CI use. |
| `live_read_only` | Real broker REST quote endpoints. Opt-in, gated, never exercised by this project. |
| `paper`, `sandbox` | Rejected with `UNSUPPORTED_CAPABILITY`: this benchmark places no orders and no broker market-data sandbox is implemented. |

The mode in the run configuration must equal `TRADING_MODE`. A mismatch is `PERMISSION_DENIED`.

## Commands

```text
brokerbench validate     --config FILE
brokerbench run          --config FILE [--out DIR] [--overwrite] [--metrics-addr HOST:PORT] [--log-level LEVEL]
brokerbench report       --run DIR [--format md|json|assumptions]
brokerbench compare      --baseline DIR --candidate DIR [--format md|json]
brokerbench capabilities
brokerbench verify       --fixtures DIR --out DIR [--loopback]
brokerbench version
```

Exit status: `0` success; `1` the command ran and failed (a verification check failed, or an internal error); `2` the input was rejected. Errors are printed as `CODE: field: message`.

- `validate` checks a configuration and everything it refers to, including the rate-budget preflight, and prints the slot counts and the configuration digest. It sends nothing.
- `run` without `--out` prints the Markdown report and stores nothing. With `--out DIR` it writes `DIR/<run_id>/{summary.json,report.md,metrics.prom}` and refuses to replace an existing run unless `--overwrite` is given.
- `verify` runs the acceptance checks and writes `validation-report.{json,md}`. `--loopback` adds the real-socket check (about 15 s).

## Everyday tasks

| Task | Command |
| --- | --- |
| Run all offline checks | `make ci` |
| Reproduce the demo | `make demo`, then read `reports/demo/comparison-delay-100ms.md` |
| Regenerate the validation evidence | `make report` |
| Try a small run | `./bin/brokerbench run --config examples/quick-fixture-run.json` |
| See what each broker supports | `./bin/brokerbench capabilities` |
| Compare two stored runs | `./bin/brokerbench compare --baseline A --candidate B` |
| Check dependencies for known vulnerabilities | `make vuln` (network) |

### Writing a run configuration

Start from `fixtures/runs/baseline.json`. The fields that matter most:

- `brokers`, `instrument_id`, `instrument_master_file`, `auth_sessions_file`.
- `plans[]`: `endpoint` (`quote_ltp`, `quote_full`, `ws_ticks`), `rate`, `window.duration`, `window.warmup`, `phase`, `timeout`, `connection`.
- `stagger`: the gap between brokers inside a slot. `stagger × (brokers − 1)` must be below half the slot interval.
- `max_budget_utilization` (default `0.5`): the fraction of each documented rate budget the run may use.
- `auth_halt_after` (default `3`): consecutive authentication failures before a broker is halted.
- `fixture.transport`: `simulated` (needs `start_at`) or `loopback` (real time, no `start_at`).
- `seed`: fixes the broker order within slots and, in fixtures, the mock's jitter.

Choose the window from the percentile you need: p50 is reliable from 10 samples, p95 from 100, p99 from 500. At one request every 5 s, p99 needs about 42 minutes.

### Writing a fault scenario

Copy `fixtures/scenarios/baseline.json`, give it a new `id` (by convention its file name), and add `faults` to a broker's `rest` or `stream` script. A REST fault has a `kind`, a `from` offset and optionally `to`, `operations`, `every`, `delay` (for `extra_latency`) or `retry_after` (for `rate_limited`). A stream fault has a `kind`, an `at` offset and optionally `duration` and `status`. Unknown fields are rejected, so a misspelt fault cannot silently do nothing. `brokerbench validate` on a configuration that names the scenario checks it.

## Reading a report

1. **Caveats first.** `FIXTURE_DATA` means the numbers describe the mock. `UNVERIFIED_ENDPOINT`, `CLOCK_NOT_COMPARABLE`, `LOW_COVERAGE`, `BROKER_HALTED` and `RUN_INCOMPLETE` each limit what the run can support.
2. **Coverage and errors.** A broker with low coverage has fewer and possibly unrepresentative samples. `429` and `Auth` are separate columns.
3. **Latency tables.** `n` is the sample size. Brackets are 95% confidence intervals. † marks a quantile resting on too few samples.
4. **Paired comparison.** A broker is called lower only when the interval of the median within-slot difference excludes zero. `inconclusive` is a result, not a failure.
5. **Quote age.** Read it per broker. Ages are compared between brokers only when their timestamps mean the same thing; otherwise the report states why not.
6. **`n/a`** is unknown or not measured. It is never zero.

## Failure diagnosis

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| `PERMISSION_DENIED: mode` | `TRADING_MODE` and the configuration disagree | Unset `TRADING_MODE` for fixture runs. |
| `RATE_BUDGET_EXCEEDED: plans` | The schedule does not fit the enforced budgets | Lower the rate, add `phase` to plans that share a rate group, or reduce the number of plans. `brokerbench capabilities` lists the budgets. |
| `INVALID_INPUT: stagger` | Stagger across brokers reaches half the interval | Reduce `stagger` or the rate. |
| `STALE_INPUT` | The instrument record or an auth session does not cover the run | Refresh the instrument master or the session; for simulated runs check `fixture.start_at`. |
| `MISSING_CAPABILITY` | The instrument has no identifiers for a broker, or the scenario scripts no stream | Add the broker keys, or drop that broker or plan. |
| `UNVERIFIED_CAPABILITY` | A live run names an endpoint not verified against documentation | See [Updating the broker facts](#updating-the-broker-facts). |
| `RUN_EXISTS` | `--out` already holds that `run_id` | Change `run_id` or pass `--overwrite`. |
| `SOURCE_UNAVAILABLE` | A referenced file cannot be read, or the metrics address cannot be bound | Check the path (relative to the configuration file) or the port. |
| Caveat `BROKER_HALTED` | Repeated authentication failures | The broker was not asked again. Fix the credential or entitlement before another run; do not raise `auth_halt_after` to push through. |
| Many `skipped_backoff` | The broker answered 429 | The run stayed within its own budget, so the budget may be shared with another client of the same account, or the documented limit has changed. |
| Many `skipped_overrun` | Responses are slower than the slot interval, or the machine is overloaded | Lower the rate; check `schedule_lag` in the report. |
| Caveat `UNRELIABLE_QUANTILE` | Too few samples | Lengthen the window. |
| Loopback delta outside tolerance | A busy machine | Rerun on an idle machine; the simulated check is the exact one. |

Run with `--log-level info` to see every failed request with its correlation ID (`run/plan/broker/slot`), status and broker error code. An interrupt (Ctrl-C) stops the run and still stores what was measured, marked incomplete; a second interrupt terminates the process.

## Reset, deletion and recovery

- **Reset the build:** `make clean` removes `bin/` and `.cache/`.
- **Delete results:** remove the run directory (`rm -r runs/<run_id>` or whatever `--out` was). A run is three files; nothing else refers to it. `reports/` is regenerated by `make report`.
- **Recovery after a crash:** a run is written to a temporary directory and renamed into place, so a run directory is either complete or absent. A leftover `.<run_id>.tmp-*` directory under `--out`, possible only if the process was killed mid-write, can be deleted. There is no state to repair; rerun.
- **Credentials:** none are stored, so there is nothing to wipe on disk. Unset the environment variables and revoke the tokens at the broker when finished.

## Live dashboards (unverified)

`deploy/` holds a Prometheus and Grafana stack for watching a run that takes real time (loopback or live). **It was never started while this project was built.** The dashboard's queries are tested against the metrics a run exports; the containers, image tags and provisioning are not.

```sh
docker compose -f deploy/docker-compose.yml up -d
./bin/brokerbench run --config fixtures/runs/loopback-baseline.json --metrics-addr 0.0.0.0:9464
# Grafana: http://127.0.0.1:3000   Prometheus: http://127.0.0.1:9090
```

`0.0.0.0` is needed only so that Prometheus inside Docker can reach the host; use `127.0.0.1:9464` when Prometheus runs on the host. The endpoint serves `/metrics` and `/healthz` and nothing else, and exists only while the run lasts. Simulated runs finish in under a second, so use `metrics.prom` for those.

## Live read-only runs

> **Unverified.** No live run has been performed. The gates below are tested; the broker-facing behaviour is not. Expect to find differences from the documentation, and treat the first live run as a test of this tool, not of the broker.

Before considering one, confirm for yourself, against the broker's current terms:

- that your account has API access and market-data entitlement for the instrument (having a trading account does not imply either);
- that automated polling of quote endpoints at your chosen rate is permitted;
- whether the broker requires a registered static IP for API access;
- that the results are for your own use. Market data is licensed; do not publish or redistribute it. This tool stores latency aggregates and no prices, but the terms are yours to check.

The run is refused unless **all** of these hold:

1. `TRADING_MODE=live_read_only` in the environment and `"mode": "live_read_only"` in the configuration.
2. `BROKERBENCH_LIVE_CONSENT=read-only-market-data-on-my-own-account` in the environment.
3. `live.max_requests_per_broker` is set, and the plans schedule no more than that.
4. Every plan is a REST quote on a broker whose endpoint and rate budget are verified. Today that is Zerodha, Upstox and Groww. Dhan and all streams are refused.
5. Credentials for each broker are in the environment (names in `.env.example`), obtained through the broker's official login flow for your own account.
6. The instrument master and auth-session files exist. Supply your own under `examples/local/` (ignored by git); the instrument must carry the identifiers each broker needs.

Procedure:

```sh
cp examples/live-read-only.example.json examples/local/run.json     # then edit instrument and file paths
export TRADING_MODE=live_read_only
./bin/brokerbench validate --config examples/local/run.json          # sends nothing
# set the consent variable and the credentials in the environment, then:
./bin/brokerbench run --config examples/local/run.json --out runs --log-level info
```

Guidance:

- Keep `max_budget_utilization` at 0.5 or lower and `auth_halt_after` at 1.
- Use one instrument, a low rate and a short window first. The example sends about 250 requests per broker over ten minutes.
- Do not run it alongside another client of the same account: rate budgets are per account or per API key, and this tool can only count its own requests.
- Synchronise the clock (NTP or chrony) and state the bound in `clock.declared_offset_bound`. Without it ages are flagged `CLOCK_NOT_COMPARABLE`.
- Run inside the cash session (Mon-Fri 09:15-15:30 IST) if freshness matters; outside it the report carries `OUTSIDE_CASH_SESSION`. Exchange holidays are not modelled.
- Never use more than one account or key to get around a limit.

Every request passes the read-only guard: only the broker's host, only its two quote paths, no redirects. Anything else is `WRITE_BLOCKED` or `HOST_NOT_ALLOWED` and aborts the run.

## Updating the broker facts

Endpoints, rate budgets and timestamp semantics live in `internal/adapters/brokers/<broker>.go`, each with a `Verification` (status, date, source URL, notes). To change one:

1. Read the broker's current official documentation.
2. Update the profile and its `Verification`; set `DocsCheckedOn`.
3. Update `docs/assumptions.md`.
4. Add or adjust the hand-written response in `internal/adapters/brokers/brokers_test.go` and the mock's rendering in `internal/adapters/fixture/render.go`.
5. `make ci`. The contract test fails if an endpoint is marked verified without a date and URL.

## Continuous integration

`.github/workflows/broker-api-benchmark.yml` (at the workspace root) runs `make setup` and then `make ci OUT=build/reports` with no credentials. `make ci` is `lint test integration-test demo report`:

| Step | What it runs |
| --- | --- |
| `lint` | `gofmt`, `go vet`, `staticcheck`, the secret scan, the dependency check, validation of every shipped configuration |
| `test` | Unit, contract and scenario tests with the race detector |
| `integration-test` | Real TLS and websocket connections on 127.0.0.1 |
| `demo`, `report` | The fixture runs, the comparison, the validation report and the benchmarks |
