# Operations

## Setup and storage

Run `make setup` with the compiler in `.go-version`. Settings in `.env.example` are environment variables. The CLI reads exported values. File storage defaults to `.local/journal` and requires a local filesystem supporting hard links and directory sync. `make seed` creates the journal and applies the two distributed manifests in order. `make serve` listens on 127.0.0.1:8080. Set `IM_ADDR` to another loopback IP and port if needed.

For PostgreSQL, provision a dedicated local fixture database and a libpq service entry for it. Use peer authentication or an operator-managed credential file. Provide a role with schema-create permission for initialization, then SELECT/INSERT on the fixture journal for refresh jobs. The serving role needs SELECT. Put the connection configuration outside the workspace.

```sh
export IM_STORE=postgres PGSERVICE=instrument_master_fixture
make seed
make serve
```

The isolated backend test uses Docker and the pinned PostgreSQL 16 image digest in `scripts/postgres-test.sh`. Preload the image during environment setup, then run `make postgres-test`. It starts a disposable database with a temporary data filesystem and external networking disabled, runs the scenario suite through `psql`, writes `.local/postgres-report.json`, and stops the container. The test uses its own database independently of `PGSERVICE`.

## Reviewing a refresh

On a fresh journal, stage a baseline and review the next effective date.

```sh
.local/imaster apply fixtures/2026-11-20/manifest.json
.local/imaster review fixtures/2026-11-27/manifest.json > .local/review.json
python3 -m json.tool .local/review.json
review_id=$(python3 -c 'import json; print(json.load(open(".local/review.json"))["review_id"])')
.local/imaster apply fixtures/2026-11-27/manifest.json "$review_id"
```

Review has no journal write. Inspect the exact before/after instruments for each changed token. This fixture changes four attribute sets, reassigns three tokens, removes seven mappings and adds one mapping. Upstox uses the ISIN-based instrument key, so the replacement listing produces a removal and an addition there. An unexpected drop in coverage merits investigation before applying. Applying the accepted revision again reports `unchanged`.

For scheduled refreshes, use a single local job per effective date after all four files and the manifest are staged. The producer can publish a complete dated directory by rename. The job runs `review`, records the revision, counts and review ID, and hands the proposal to the reviewer. Apply the accepted ID from that review. An overlapping job retries its sequence check and either observes an identical commit or returns a stale/conflicting review. On source unavailability retry the same staged directory with a bounded attempt count. On checksum, identity or specification errors, fix the staging inputs and generate a fresh review. The repository supplies this scheduling design and CLI; operators choose their scheduler and cadence.

## Diagnostics

- `/health` returns 503 for an empty, unreadable or corrupt journal. Once ready, it returns snapshot count, latest effective date, row counts and observation age in seconds by broker. Static fixture ages naturally increase.
- `/v1/metrics` counts completed requests by outcome and accumulates processing microseconds since process startup. JSON request logs carry a correlation ID and HTTP status. Each CLI run writes one terminal job event with job ID, outcome and duration to stderr. Aggregate these events by job and code for refresh counts. CLI results and error envelopes go to stdout. API logs exclude query strings, raw rows and credentials.
- `INVALID_INPUT` indicates malformed input, a bad checksum, conflicting identity evidence or invalid contract units. A source error includes the broker and record number when available. `STALE_INPUT` indicates an outdated observation, effective date or review ID.
- `UNSUPPORTED_CAPABILITY` covers unknown brokers, unsupported exchanges or outside-slice segments. `PERMISSION_DENIED` covers disallowed execution modes and HTTP methods. All HTTP mutations return 405. `SOURCE_UNAVAILABLE` covers missing sources, unavailable storage and empty registry reads. Check the selected database, permissions and schema initialization.
- `AMBIGUOUS_LOOKUP` returns HTTP 409 with candidates. Qualify by venue, series, segment or canonical ID. `NOT_FOUND` on an expired token can be investigated with the last valid date. Use the reported snapshot effective date and source observation times to diagnose a carried-forward answer.

## Recovery and deletion

Stop the writer before maintenance. To reset without deleting history, point `IM_DATA_DIR` at a new directory, or create a fresh dedicated PostgreSQL database and switch `PGSERVICE`. Replay the retained trusted manifests in effective-date order. Compare revision hashes and as-of results with the exported report before switching readers. Replay recreates ingestion timestamps. For exact audit recovery, restore the original journal directory or a consistent PostgreSQL backup.

Operators may delete the dedicated journal directory or fixture database after confirming its path/name and preserving any required backup. Remove exported reports separately. Generated fixtures can be recreated with `python3 scripts/generate_fixtures.py`. File storage ignores unpublished `.stage-*` files left by an interrupted writer. Inspect corrupt entries offline and restore a trusted backup or rebuild in a new store. A missing last entry requires comparison to a retained revision/report or backup to detect truncation.

## Verification

`make ci` checks fixture regeneration, formatting, vet, unit and contract tests, race-checked integration tests, offline scans and the report. `make demo` and `make report` work from an empty state in temporary storage. The CI workflow provisions Go, invokes the same verification command and runs `make http-test` to verify the loopback listener across two commits. The installed compiler, local advisory baseline and synthetic files are sufficient for all verification steps. The report includes local measurements and explicitly identifies the broker integration status.
