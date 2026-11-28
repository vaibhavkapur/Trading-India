# Examples

Both files are run configurations (`run_config/v1`). Paths inside a configuration are relative to the configuration file.

## `quick-fixture-run.json`

Two mock brokers, one REST plan at one request every 2 s and one tick stream, five minutes of virtual time. It finishes in well under a second and needs no network and no credentials.

```sh
make build
./bin/brokerbench validate --config examples/quick-fixture-run.json
./bin/brokerbench run      --config examples/quick-fixture-run.json              # Markdown report on standard output
./bin/brokerbench run      --config examples/quick-fixture-run.json --out runs   # stored under runs/quick-fixture-run/
```

What to look for in the report:

- the `FIXTURE_DATA` and `SIMULATED_TIME` caveats at the top;
- 150 measured slots per broker, all successful;
- round-trip p50 near 40 ms for groww and 50 ms for upstox, which are the mock's scripted latencies and nothing else;
- p99 marked † : 150 samples are too few for a reliable p99 (500 are needed);
- connect and TLS shown as `n/a`: the connection is reused and the handshake happened during warm-up;
- the quote-age comparison refused, because Groww stamps the last trade and Upstox the quote.

Change `"scenario_file"` to `../fixtures/scenarios/faults.json` and `"brokers"` to all four to see rate limiting, an authentication halt, server errors and a timeout classified separately.

## `live-read-only.example.json`

A template for a live read-only run against Zerodha, Upstox and Groww. **It has never been run against a broker**; see the warnings and the checklist in [docs/runbook.md](../docs/runbook.md#live-read-only-runs).

As shipped it cannot run: it names an instrument ID to replace and two files under `examples/local/`, a directory ignored by git, that only the operator can supply:

- `local/instrument-master.json` (`instrument_master/v1`): the instrument with the identifiers each broker needs. `fixtures/contracts/instrument-master.json` shows the shape.
- `local/auth-sessions.json` (`auth_sessions/v1`): one session per broker with its validity and the `market_data:read` scope. It describes sessions and holds no token; tokens come from the environment.

The template is deliberately conservative: one request every 5 s per plan, half of each documented rate budget, a hard cap of 300 requests per broker, and a halt on the first authentication failure.
