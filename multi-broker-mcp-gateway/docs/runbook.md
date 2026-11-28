# Running the gateway

## Local verification

Run `make setup` once. Use `make lint` for Ruff lint, security rules and formatting, `make test` for domain, consent, adapter and fault cases, and `make integration-test` for SDK stdio and restart tests. `make security` checks every locked release against the dated PyPI advisory snapshot and runs detect-secrets locally with online verification disabled. For a dependency update, refresh the lock, run `.venv/bin/python scripts/security.py --refresh` with network access and review the snapshot. Offline checks cover advisories known on the snapshot date.

`make ci` runs the checks and generates a validation report. The repository workflow preinstalls locked dependencies and then runs verification in a network-isolated Linux namespace. For an offline setup, provide uv, a matching Python 3.12 interpreter and a prepared uv cache, then use `UV_OFFLINE=1 make setup`. The demo always launches a fixture-only child. `make serve` starts the stdio server in the configured mode.

## One authorized Kite funds read

Use the broker's user-mediated Kite login to obtain the user's approved API key and access token. For one private stdio process, set `TRADING_MODE=live_read_only`, `GATEWAY_KITE_FUNDS_CONSENT=granted` and `GATEWAY_CONSENT_EXPIRES_AT` to a future ISO 8601 timestamp with timezone. Inject `KITE_API_KEY` and `KITE_ACCESS_TOKEN` from your local secret store into its environment. The server reads environment variables directly. The example env file documents names only.

Initialize the client, list tools, then call `get_funds` with `{"accounts":["zerodha:local"]}`. That alias refers to the single session credential supplied at launch. It returns the broker's equity segment `available.cash` in INR. Retain local control over the client and where it sends tool results. Stop the process to withdraw its local grant. Revoke broker authorization through the provider when appropriate.

The adapter sends only HTTPS GET to the fixed Kite segment-margin endpoint with redirects and environment proxies disabled. It caps the response at 64 KiB, spaces attempts at least one second apart per process and permits one retry after a network error, within the overall read deadline. Use one instance per credential to preserve that rate bound.

## Diagnose, recover and delete

- A successful MCP ping verifies process health. Each completed query writes one allowlisted JSON event to stderr with a correlation ID, duration, outcomes, coverage, source error counts and oldest known age. An SDK-level protocol failure may precede a gateway trace. Never enable raw protocol recording for a credentialed client.
- `INVALID_INPUT` indicates an unsupported version, field or account format. `PERMISSION_DENIED` indicates a missing or expired grant, wrong alias, or rejected broker authorization. Kite 401/403 invalidates the session locally. Supply a newly authorized session and restart.
- `UNSUPPORTED_CAPABILITY` identifies a missing tool or dataset. `STALE_INPUT` means a requested age limit could not be met. Check source timestamps, including nulls. `INVALID_SOURCE` indicates a contract violation. Inspect the synthetic fixture or the official response contract before retrying.
- `SOURCE_TIMEOUT` and `SOURCE_UNAVAILABLE` identify source failures. Read the sibling results and retry later. `RATE_LIMITED` indicates admission or provider throttling. Honor the cooldown. If the broker supplied no usable Retry-After, verify its cooldown before restarting.
- Restarting resets counters, in-memory grants and snapshots. The fixture data remains reproducible. Delete generated `build/` reports when no longer required. Remove `.venv/` and the local `.cache/` to reset the installation. Restore the checked-in fixture and lock, then run setup and CI again. The gateway does not persist live responses. Delete any client-side history or exported logs under that client's retention policy.

## Benchmark

The sample validation report records the first local baseline for 200 sequential two-account holdings queries after one warmup. It measures the service path in microseconds with a disabled trace sink, excludes SDK startup and network time, and records OS, architecture and Python version. Inputs are fixed by the fixture SHA-256. Compare reruns on the same machine against the recorded median and p95. Investigate a sustained p95 over three times that baseline across three local runs. This is a regression signal for the fixture workload.
