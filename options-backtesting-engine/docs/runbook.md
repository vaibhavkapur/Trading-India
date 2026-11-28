# Running and recovering a replay

Use the commands in the README from the project directory. `TRADING_MODE` defaults to `fixture`. The example environment file lists the only mode. The runtime does not accept credentials. A local filesystem with atomic renames is required for publishing snapshots and reports.

## Verification

- `make lint` checks formatting, imports, correctness and Ruff security rules.
- `make test` runs contract, scenario and CLI tests. `make integration-test` runs CLI concurrency, rerun, failure recovery and fixture regeneration checks.
- `make audit` checks locked wheel hashes, installed versions against a dated PyPI release advisory snapshot, source imports and credential patterns. Its coverage is limited to the pinned releases and patterns in the scanner. Refresh the release evidence and wheel hashes together when updating dependencies.
- `make ci` runs lint, audit, tests and the demo. Repository CI provisions hash-locked wheels first, then performs setup and verification in a network-disabled container. To prepare an offline wheelhouse for another machine, use a matching Python version, OS and architecture with `python3 -m pip download --only-binary=:all: --require-hashes -r requirements.lock -d /path/to/wheels`.
- `make report` exports the complete report and assumptions. Compare the first spread, third-week partial loss and held-out results against the checked-in validation record. Repeated runs with identical inputs and engine version produce identical report bytes.

## Job status and diagnostics

Each invocation emits one structured status event to stderr containing the job ID, duration and success counts or failure category. Exit status 0 means the job produced a report. Review its issue counts and unresolved positions to assess data quality. Each fill carries quote age and IDs for tracing it back to the Parquet source. Pass separate output filenames to retain concurrent reports for different configurations.

- `INVALID_INPUT` identifies malformed timestamps, prices, units, ambiguous versions or incompatible strategy schedules. Fix the input and rerun.
- `MISSING_CAPABILITY` identifies an unsupported schema, segment, provider capability or policy. Provide the documented fixture shape.
- `PERMISSION_DENIED` identifies an unsupported mode or source. Use the synthetic fixture.
- `SOURCE_UNAVAILABLE` identifies missing inputs or an unreadable snapshot/output. Check paths, permissions and available space.
- In the report, `NO_ELIGIBLE_CONTRACT`, `MISSING_QUOTE`, `STALE_INPUT`, `INCOMPLETE_SPREAD` and `UNKNOWN_DEPTH` explain coverage gaps. `INSUFFICIENT_DEPTH`, `NO_LIQUIDITY` and `INSUFFICIENT_MARGIN` explain constrained fills. `OPEN_POSITION` and `MISSING_FIXING` explain unknown P&L.

Ctrl-C stops the local job. The last published report survives an interrupted replacement. A crash may leave an unpublished temporary file or directory. For reset or deletion, remove the generated `build/` directory while jobs are stopped, along with any custom output/cache paths you selected. The JSON inputs are the source of truth. Run `make fixtures` to regenerate the two tracked examples and `make report` to rebuild snapshots. Remove `.venv/` to discard the local environment.
