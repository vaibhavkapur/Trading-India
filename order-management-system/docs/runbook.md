# Operator runbook

## Start and inspect

Run commands from the OMS directory. `make setup` builds `build/oms` with vendored modules and embedded browser assets. `.env.example` lists the environment settings. Export overrides in the invoking shell. The executable accepts fixture mode only. Use a numeric loopback listen address.

```sh
make serve-demo                 # fresh populated desk, disposable on exit
make serve                      # separate persistent desk at build/orders.sqlite
```

The following requests target a locally running `make serve` process. A repeated identical placement is safe and returns the current order view.

```sh
curl -sS http://127.0.0.1:8094/api/v1/health
curl -sS -H 'Content-Type: application/json' --data-binary @examples/place.json http://127.0.0.1:8094/api/v1/commands
curl -sS http://127.0.0.1:8094/api/v1/orders/EXAMPLE-1/events
curl -sS http://127.0.0.1:8094/api/v1/metrics
```

Post the [two-leg example](../examples/basket.json) to `/api/v1/baskets` to try paper basket coordination. Look up `/api/v1/baskets/PAIR-01` to retrieve the leg order IDs. Each order has its own journal and execution evidence.

Use a dedicated PostgreSQL database and a role allowed to create the OMS tables for persistent PostgreSQL operation. Supply a PostgreSQL URL through the process environment. Keep any local connection credentials in private configuration. The CLI emits redacted error codes. For PostgreSQL tests, `OMS_TEST_POSTGRES_URL` points to a test database where the role may create schemas. Tests allocate a random disposable schema and drop only that schema.

```sh
OMS_POSTGRES_URL=postgresql://localhost/oms_fixture make serve
OMS_TEST_POSTGRES_URL=postgresql://localhost/oms_fixture make postgres-test
```

## Recover an order

1. Inspect **Reconciliation** and the order's journal. `claimed` means the process crossed the dispatch boundary. `awaiting` means a synthetic receipt supplied a broker order ID. `uncertain` means execution evidence is missing or inconsistent.
2. Use the fixture broker's latest cumulative snapshot for this order. Retain its effective day, fill identity and source sequence. In the demo the operator can generate the next synthetic snapshot with **Record evidence**. Use the API for exact existing source IDs, timestamps or fill details.
3. Enter the correlated request ID to settle a pending change. A terminal fill closes pending work. A newly confirmed partial fill keeps an unrelated amendment or cancel pending. Inspect confirmed units and revised terms before issuing another command.

Starting the server replays the journal and reconstructs the blotter. A persisted revision ahead of its journal stops startup for investigation.

On a version conflict, reload the view and reconsider the requested change. On stale evidence, inspect the existing source sequence before loading a newer snapshot. Use the exact original command ID and body to check a caller retry. Inspect `/api/v1/outbox` for an interrupted delivery. A new placement would create a distinct economic instruction.

## Recovery, reset and deletion

Stop the server with Ctrl-C. For SQLite, take a consistent copy with SQLite's backup facility or copy the database and any WAL/SHM files together while all clients are stopped. Use a PostgreSQL database backup for PostgreSQL. Restore the entire OMS store including its receipts and outbox. Start with `make verify`. If only a materialized view differs, run `make rebuild` on the restored database and verify again. Corrupt journal entries require restoring a known-good backup.

For a fresh local session, point `OMS_DB` to a new file. To delete retained synthetic data, stop all clients, remove the specific SQLite database and associated WAL/SHM files, or remove the dedicated fixture database using its database administrator. Remove exported reports and backups separately. `serve-demo` deletes its temporary directory on graceful exit. A hard process kill can leave that directory under the system temp directory.

## Verification and troubleshooting

`make ci` uses only the project files and installed toolchain. An unavailable C compiler, disabled CGO, or Go older than 1.25 will block the SQLite build. Run the PostgreSQL suite separately with its test URL. `make security` checks pinned Go/npm runtime versions against the dated OSV batch, verifies vendored contents and scans source and vendor files for credential patterns. The offline snapshot has a fixed observation date. Refresh it and its hashes from upstream sources when changing dependencies, and review any advisory matches.

`SOURCE_UNAVAILABLE` at startup can indicate an inaccessible database, an unwritable directory, or an unavailable listen address. Check those settings and database service logs locally. Request logs contain operation, duration, result and generated correlation ID. All UI/API responses and reports use synthetic IDs. The fixture date does not follow the host's current day.
