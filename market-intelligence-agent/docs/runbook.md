# Local runbook

## Setup and configuration

Run commands from the project root. Python 3.9+, SQLite and the Asia/Kolkata zone are required. `make setup demo` uses the Python standard library. For the full development gates, run `make setup-dev` then `make ci`. To provision Ruff offline, place the platform wheel named in `requirements-dev.lock` in a local wheelhouse and run the following.

```sh
PIP_NO_INDEX=1 PIP_FIND_LINKS=/path/to/wheelhouse make setup-dev
make ci
```

An already provisioned runner can use `make ci RUFF=/path/to/ruff`. The project-root GitHub workflow provisions its tool first and runs the verification steps in a Linux network namespace with networking disabled. The security gate checks the empty third-party runtime lock, reviews runtime imports against a standard-library allowlist, runs Ruff security rules as part of lint, and scans distributable files for credential signatures. The host Python and SQLite patch levels are recorded in the report and managed by the runtime provider.

Environment names and defaults are in `.env.example`. Export them in the shell when overriding defaults. `TRADING_MODE=fixture` is the supported mode. `BRIEF_DB` overrides the database path. Pass `--config`, `--feeds` or `--db` before the subcommand to override paths. Inputs are snapshots of generated local files. Run `python3 scripts/generate_fixtures.py` to regenerate the bundled fixture sources.

## Schedule, replay and inspect

```sh
export PYTHONPATH=src
python3 -m market_intelligence tick --now 2026-11-26T16:59:59+05:30
python3 -m market_intelligence tick --now 2026-11-26T17:00:00+05:30
python3 -m market_intelligence replay --from 2026-11-26 --through 2026-11-27
python3 -m market_intelligence status
```

Invoke `tick` from cron or a host scheduler. It uses the current IST date, returns `not_due` before the configured cutoff and reuses the published edition after the cutoff. An example cron entry follows. Substitute the actual project and Python paths when configuring a scheduler. Installation is manual.

```cron
*/5 * * * * cd /absolute/path/to/market-intelligence-agent && PYTHONPATH=src /usr/bin/python3 -m market_intelligence tick >> build/scheduler.jsonl 2>> build/jobs.jsonl
```

Run `make demo` once to create the build directory before using those log paths. Use `replay` to backfill missed IST dates in inclusive ranges up to 366 days. To query stored evidence after moving the original files, take the snapshot ID from the JSON brief and use it with the same database and registry.

```sh
python3 -m market_intelligence brief --as-of 2026-11-27T12:00:00+05:30 --snapshot "$SNAPSHOT_ID"
```

## Diagnose and recover

- A partial edition exits successfully. Inspect `coverage.sources` for the most recent known check, its age and the warnings. Inspect `counts.omitted_stories` for the headline cap. At the demo cutoff the BSE poll time and age are null.
- `invalid_input` names the rejected field. Check schema versions, offset-bearing timestamps, event chronology, hashes and quote spans. Fix the fixture and rerun. A failed validation publishes no edition.
- `permission_denied` indicates a rights, source, path or archived-registry mismatch. Check the synthetic source ID and registry. `missing_capability` identifies an unsupported mode, feed format, passage type or database schema.
- `source_unavailable` may identify an absent archived snapshot or an unreadable store. Check the selected database, its directory permissions and available disk space. SQLite waits up to ten seconds for another writer. After a lock or interrupted process, rerun the same key.
- The first committed edition is immutable, including a partial one. Use a separate `--db` path to compare corrected fixtures at the same cutoff. A conflicting explicit snapshot yields `edition_snapshot_conflict`. Job logs carry only correlation ID, outcome and elapsed milliseconds. Errors carry a code and field.
- To reset, stop writers, back up the database if the editions are needed, then remove the selected database and any corresponding SQLite sidecar files. To delete all generated outputs, also remove reports and scheduler logs under `build/` and any custom destinations. The next command initializes a fresh store. Restore a consistent SQLite backup or regenerate from the original fixture snapshot to recover.

`make report` independently rebuilds both reference editions in memory, evaluates them against the oracle and writes `build/validation.json`. A failed acceptance check exits nonzero. The text example and baseline report are under `examples/`.
