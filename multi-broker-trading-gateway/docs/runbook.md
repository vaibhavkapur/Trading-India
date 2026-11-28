# Running the gateway

## Offline verification

From the project directory, `make setup` builds `bin/gateway`. `make lint` checks formatting and runs go vet. `make test` runs the race-enabled suite, and `make integration-test` exercises REST, WebSocket, replay and broker contracts. Tests use synthetic responses and loopback sockets. `make ci` also scans the repository and regenerates the report. `make postgres-test` separately verifies a real database.

Use Go 1.27.4 for the recorded advisory baseline. If multiple Go installations are present, set `GO=/absolute/path/to/go` on make commands. The local CI targets disable module downloads and use vendored dependencies. The hosted workflow provisions its runner and toolchain before invoking those targets. The checked-in results were obtained locally.

## Modes and credentials

The server defaults to fixture mode. The environment example lists names and defaults. The executable reads exported environment variables. It does not load an env file automatically. Keep secrets in the process environment or secret manager. Loopback access assumes a trusted local user and trusted local processes.

- For paper simulation, start with `TRADING_MODE=paper make serve`. Both offline modes use the catalog's fixed synthetic trading day.
- For a controlled live read probe, explicitly set `TRADING_MODE=live_read_only`, `BROKER_ACCESS_CONFIRMED=yes`, and `READ_ONLY_BROKERS` to a comma-separated list of entitled brokers. Set only their read tokens using the names in the environment example. Zerodha additionally needs its API key. Start the server and request the broker's profile. For example, run `curl -sS http://127.0.0.1:8080/v1/brokers/upstox/profile`. A successful response carries a timestamp and a nullable cash flag. The probe shares the server's rate limiter and returns only normalized fields.
- For an authorized Upstox sandbox app, set `TRADING_MODE=sandbox`, `BROKER_ACCESS_CONFIRMED=yes`, `UPSTOX_SANDBOX_TOKEN` and `SANDBOX_CATALOG`. Generate the token through the broker's sandbox app. Use the catalog JSON schema from the fixture, change source to `operator_verified_sandbox`, and supply the actual dated sandbox instrument mapping, checked tick, lot, opaque account alias and permitted maximum size. Include only verified Upstox token entries. Use a current observation time and effective window. The embedded fixture is rejected as sandbox configuration. Submit a v1 delivery limit order through the same REST API. Use a unique account alias and isolated state directory/database for each sandbox account.
- Keep one remote gateway per broker identity and account. Other applications can consume the same provider quota. Pause on provider throttling and review entitlement before probing again. A server restart resets its in-process limiter.

## PostgreSQL

Set `GATEWAY_DATABASE_URL` to a connection string for a dedicated database and role. The role needs permission to create and access `mbtg_journal_v1`. Use a private Unix socket locally or verified TLS for a remote database. Omit this variable to select file storage. If the configured database is unavailable, startup fails.

Install PostgreSQL server utilities or point `PGBIN` at a directory containing initdb, postgres and pg_ctl. Run `make postgres-test` as an unprivileged user. The test creates a temporary cluster with a private Unix socket, tests contention and recovery, stops it, and deletes only the test directory. Alternatively, explicitly supply `MBTG_TEST_DATABASE_URL` for an empty disposable test database. The test leaves its records in an explicitly supplied database.

## Diagnosis and recovery

- **UNKNOWN_OUTCOME**. Retain the original client ID. Query the order and POST to its reconcile route. Fixture/paper require a matching saved receipt. An Upstox sandbox timeout remains UNKNOWN when the sandbox supplies no authoritative status read. Inspect authorized broker evidence outside the gateway. The MVP exposes no forced state change or automatic resubmission for such an order.
- **Conflicting client ID**. Compare the original command and its parameters. For a deliberate change to an acknowledged order, use its modify or cancel route with a fresh command key.
- **Permission, stale catalog or unsupported capability**. Inspect the capability matrix, account alias, effective dates, lot/tick and selected mode. Recheck provider scopes, data rights and entitlements before updating local configuration.
- **Unavailable or unhealthy journal**. Stop the service and preserve the journal. Check for another writer, filesystem capacity, permissions and database connectivity. Restart once storage is healthy. A corrupt complete record stops replay. Restore a known-good consistent backup and reconcile outstanding orders. Recreating a journal discards the idempotency history.
- **Interrupted stream**. Reconnect with the last fully processed cursor. A cursor beyond the journal history is rejected. Re-read from zero if intentionally switching to a new fixture dataset.
- **Performance**. The measured reference on Darwin/arm64 with Go 1.27.4 was 13.4 ms per synthetic intent for 100 sequential submissions. Each submission included three synchronous file appends. For repeated runs on comparable storage, investigate a mean over twice that reference. Timing is diagnostic and is excluded from deterministic correctness assertions.

## Retention, reset and scans

File storage lives under `.state/<mode>/journal.jsonl` by default with owner-only created files and directories. The journal retains order fields, opaque references and status updates. Broker profile response bodies are discarded after normalization. Keep storage and backups private. The demo uses and removes its own temporary directory. For a deliberate local reset, stop the server and move the selected mode directory aside to start fresh. Delete that backup when its retention period ends. For PostgreSQL, use a consistent database backup before a reset, then remove only the dedicated mode's rows or retire its dedicated database while the server is stopped.

`scripts/security.py` compares pinned modules, the active Go runtime and toolchain with a dated subset of the official Go advisory ranges. It verifies the vendored tree digest and scans first-party files for credential patterns. Refresh the snapshot with `python3 scripts/security.py /path/to/vulndb.zip` after obtaining the official Go archive. Review and regenerate the vendor digest after an intentional dependency upgrade. Secret patterns and the dated snapshot have finite coverage. The validation report uses synthetic identifiers and does not persist secrets.
