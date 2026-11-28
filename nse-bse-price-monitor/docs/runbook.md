# Local operation

Install Go 1.27.4, Make and Python 3.9+ before running offline. Run from the project root. The Makefile accepts an explicit Go binary, for example `make GO=/opt/go1.27.4/bin/go ci`. It can also discover the pinned toolchain already installed in the adjacent aggregator workspace. Every command works with an independent installation. The application defaults to fixture mode. Set the optional environment variable in .env.example directly in the shell.

```sh
make setup
out/monitor replay -config fixtures/config.json -feed fixtures/quotes.jsonl -out out/report.json
make lint test integration-test security
make metrics
```

The command writes JSON to stdout by default and structured job status to stderr. Successful and partial research jobs exit zero. A redacted failure exits nonzero and leaves an existing report intact. Read the job ID, status, per-code counts and line diagnostics before consuming a report. An unmatched pair means it never produced a valid join. The per-venue age metric describes arriving quotes, while event age describes the older leg at join time.

## Diagnose a replay

- `awaiting_counterpart` is expected while the first valid book arrives. Persistent absence or a feed with quotes from only one side produces partial coverage.
- For `stale_input` or `unaligned_quotes`, inspect exchange, receive and ingest times. Fix the source or change the research policy explicitly. The preceding cached leg can cause a stale join.
- For `crossed_quote`, `non_equivalent_series`, `isin_mismatch` or missing top of book (`unsupported_capability`), supply a new valid quote for the affected listing. The previous book was invalidated. For `unknown_listing`, check the registry.
- For fatal `invalid_input`, check JSON, unknown fields, unique IDs, ingest order, bounds and fee configuration. For `source_unavailable`, check that both files exist, the feed is nonempty and the report directory is writable. For `permission_denied`, check source and fixture mode.
- Rerun the whole file after correcting it. A replay reconstructs state from scratch. To reset or delete local results, remove the generated out directory. Build caches live under .cache and can also be deleted. A hard process termination may leave a hidden .monitor-* temporary file in the output directory, which can be deleted once all writers have exited.

## Verification

`make ci` runs the offline verification suite. The standalone repository workflow provisions the pinned compiler before invoking this target. The audit checks the Go graph for external modules and network, subprocess and FFI packages, compares the pinned runtime against the bundled Go fix-version index, and searches project sources for common credential patterns without printing matches. Update the index and compiler together when reviewing newer advisories. The snapshot has a retrieval date and provides no coverage for advisories published after that date.

The independent Python Decimal reference verifies quantities, both rounded fees, gross and estimated net for every observation. The reference baseline is in docs/validation.json. No source, fixtures, benchmark or verification command needs an account.
