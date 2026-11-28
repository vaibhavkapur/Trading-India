# Running and verifying the lab

Run the Make targets from the lab directory. Python 3.9+ and Make run the entire demo, test suite and reports without a package install. `requirements.lock` records the empty runtime dependency set. Set `PYTHON=/path/to/python` as a Make variable to use a specific interpreter.

## Verification

`make ci` checks setup, pinned Ruff lint and formatting, security rules, dependency and credential patterns, unit/contract tests, CLI scenarios and report generation. Supply Ruff 0.17.6 on PATH, in `.venv/bin`, or with `make ci RUFF=/absolute/path/to/ruff`. To provision from a local wheelhouse:

```sh
python3 -m venv .venv
.venv/bin/pip install --no-index --find-links=/path/to/wheelhouse -r requirements-dev.txt
make ci
```

The repository workflow provisions verification tools before running the checks in a Linux network namespace with networking disabled. The offline dependency check enforces an empty runtime lock and reviewed standard-library imports. Ruff security rules inspect Python source. The text scan checks common credential patterns. OS, interpreter and development-tool vulnerability advisories require separate maintenance.

## Reports and performance

`make report` writes three synthetic JSON files under `build/`. Set `OUT=/path/to/results` to change the destination. Analysis includes the versioned window, capabilities, assumptions, feature rows, coverage, quality counts and statistics. Sampling uses a fixed seed and generator. CPU timings and stderr job IDs vary. Run `make benchmark` separately for the same warmup and three measured passes.

Compare the median snapshots/second to the recorded baseline using the same seed, count, workload digest, runtime and architecture. Use the recorded median as the local comparison target. Investigate sustained differences across repeated runs on an otherwise idle machine. The benchmark excludes disk and generation. It supplies no production performance guarantee. [Baseline and raw timings](../examples/benchmark-baseline.v1.json)

## Private local files

The default execution mode is `fixture`. Environment variables are read from the process. For a licensed input already normalized to this contract, put both files in a private directory outside the project. Set the envelope’s window mode to `private_read_only`. Supply permission for local analysis and storage explicitly:

```sh
TRADING_MODE=private_read_only python3 -m microstructure analyze \
  /private-data/window.json --confirm-private-rights --output /private-data/features.json
```

This mode requires a file destination. The new report is created with owner-only permissions. Keep the directory and backups under the licensee’s control. Public CI exercises this path only with temporary synthetic files.

## Diagnostics and recovery

A successful CLI job exits 0. Data or capability failures exit 2 and write a structured status record to stderr. Capture stderr for job counts and duration. Exit 130 indicates interruption. For analysis jobs, coverage and per-flag counts explain partial results.

- `INVALID_INPUT` identifies a malformed field, duplicate ID/key, invalid tick, reversed book side, exceeded bound or conflicting paths. Fix the file, then replay the complete window.
- `UNSUPPORTED_SCHEMA` requires an adapter to this contract version. `MISSING_CAPABILITY` identifies an unsupported venue, feed granularity or explicitly required feature.
- `SOURCE_UNAVAILABLE` identifies an unreadable or missing source. `PERMISSION_DENIED` covers mode, rights and private-path failures. `OUTPUT_UNAVAILABLE` identifies a destination that could not be written.
- `STALE_INPUT`, missing depth and negative gaps are data-quality flags in a successful report. Inspect the affected row and counts. Increase a threshold only when the source’s clock and sampling characteristics justify it.

Each output is replaced only after a complete successful analysis. A prior report can therefore survive a failed rerun. Inspect job status before consuming it. Jobs have no database, cursor or server to reset. Delete generated reports in the chosen output directory to reset. Restart from the same input and configuration to recover. For private deletion, remove input copies and derived reports, including backups, according to the applicable retention agreement.
