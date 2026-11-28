# Runbook

How to set up, run, reset and diagnose the engine. Everything here is local and offline
apart from the first `make setup` and the optional `make audit`.

## Setup

Needs Python 3.9 or newer, `make`, and network access to PyPI once.

```bash
make setup     # creates .venv and installs requirements.lock (binary wheels only)
make health    # validates settings, configuration and the fixture dataset
make ci        # every offline gate
```

`make setup PYTHON=python3.12` picks a different interpreter, and `make setup VENV=name`
(with the same `VENV=name` on later targets) a different environment directory. The lock
files pin the versions the project was verified with on CPython 3.9.6; whether every pin
installs on another Python version has not been tested. Versions are pinned, artefact
hashes are not. `requirements-runtime.lock` holds what the engine imports;
`requirements.lock` adds the development tools.

Python 3.9 no longer receives security fixes, and several development tools have known
advisories with no fixed release for it (see the validation report). Moving to a supported
Python and re-pinning is the fix; it needs the fixture hashes and report to be re-verified
on the new interpreter.

No secrets, keys, tokens or account identifiers are needed, and none should be added.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `TRADING_MODE` | `fixture` | Only `fixture` runs. `paper`, `sandbox` and `live_read_only` exit 13; anything else exits 12. |
| `FACTOR_ENGINE_CONFIG` | `config/baseline.toml` | Research configuration |
| `FACTOR_ENGINE_FIXTURES_DIR` | empty | Overrides `[data].fixtures_dir` from the configuration |
| `FACTOR_ENGINE_OUTPUT_DIR` | `reports/latest` | Where `report` writes |
| `FACTOR_ENGINE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

`.env.example` lists the same names. The Makefile does not read a `.env` file; export
variables in the shell or pass them on the command line (`make report TRADING_MODE=fixture`).
The CLI flags `--config`, `--fixtures-dir` and `--output-dir` override the environment.

Research settings live in `config/baseline.toml`, which is versioned (`config_version = 1`)
and validated on load. Its SHA-256 is written into every report, so a report can be matched
to the configuration that produced it. To try a change, copy the file and point
`FACTOR_ENGINE_CONFIG` at the copy.

## Running

```bash
make demo                # prints the walk-through; writes nothing
make report              # writes reports/latest/
make status              # state of the last report run in the output directory
PYTHONPATH=src .venv/bin/python -m factor_engine report --deadline-seconds 60
```

`report` writes `report.json`, `report.md`, `run_metadata.json`, six Parquet tables and
`status.json`. Logs are JSON lines on stderr; every line of a run carries the same `run_id`,
which also appears in `status.json` and `run_metadata.json`.

`status` describes the last `report` run only. `demo` and `health` do not write it.

## Diagnosing failures

The process exit code names the category. The error is printed as JSON on stderr with
`code`, `message` and `details`, and `report` also records it in `status.json`.

| Exit | Code | Usual cause | What to do |
| --- | --- | --- | --- |
| 10 | `INVALID_INPUT` | A fixture table or the cost schedule no longer matches the hash in the manifest, or a row breaks a rule (off-tick close, non-finite level, duplicate key) | `make verify-fixtures`; restore the dataset (see Recovery) |
| 11 | `SCHEMA_MISMATCH` | Manifest or table schema version or columns differ from what the code expects | Use a dataset written by this version of the generator |
| 12 | `CONFIG_INVALID` | Unknown `TRADING_MODE`, bad log level, or a configuration value out of range | Read `details`; fix the named key |
| 13 | `MISSING_CAPABILITY` | A mode other than `fixture` was requested | Unset `TRADING_MODE` or set it to `fixture` |
| 14 | `STALE_INPUT` | Prices or the benchmark end before the calendar does, or history is too short for one rebalance | Restore the dataset |
| 15 | `PERMISSION_DENIED` | The manifest does not declare the dataset synthetic | Use the committed fixture; do not point the engine at other data |
| 16 | `SOURCE_UNAVAILABLE` | Fixture directory, table, manifest or configuration file is missing | Check the path in `details`; `make fixtures` if the dataset is gone |
| 17 | `LOOKAHEAD_VIOLATION` | The decision time is before the close a signal reads, or execution is not after the signal | Check `[lags]` in the configuration |
| 18 | `INFEASIBLE_CONSTRAINTS` | `top_n * name_cap < 1`, or sector caps cannot hold a full portfolio | Raise a cap or `top_n` |
| 19 | `RECONCILIATION_BREAK` | A ledger identity failed. This is a bug, not a data problem | Keep the logs and the configuration; do not use the outputs |
| 20 | `DEADLINE_EXCEEDED` | The run passed `--deadline-seconds` | Raise the deadline; the previous outputs are still in place |
| 2 | check failed | A scenario check or failure scenario did not hold, or `--check` found a difference | The JSON output lists `failed_checks` |
| 1 | unexpected | An error that is not an `EngineError` | The traceback is on stderr; treat as a bug |
| 3 / 4 | `status` | No status file / last report run did not succeed | Run `make report` |
| 130 | cancelled | Interrupted with Ctrl-C | Run again |

Other things to check:

- `make health` prints the dataset ID, last price and benchmark dates, and price coverage.
  It fails with the same codes as a run, without doing the simulation.
- `make lint` failing on `docs/assumptions.md` means the register in
  `src/factor_engine/assumptions.py` changed; run `make assumptions`.
- A contract test failing on `examples/` means the committed sample no longer matches the
  code; run `make examples` and review the difference before committing it.
- `ModuleNotFoundError: factor_engine` means `PYTHONPATH=src` is missing; the Makefile sets
  it, direct invocations must too.

## Local reset

```bash
make clean     # removes reports/ and tool caches
make reset     # make clean, then removes .venv
make setup     # rebuild the environment
```

Neither touches `fixtures/`, `config/`, `examples/` or source files.

## Data deletion

All data the engine produces is under the output directory (`reports/` by default) and in
tool caches (`.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.hypothesis`, and `build/` for
the audit's advisory cache). `make clean` removes all of it. Tests write only to temporary directories that pytest removes.

The engine stores no credentials, account data, holdings or personal data, so there is
nothing of that kind to delete. If a `.env` file was created locally, it holds only the
settings above; delete it with the checkout. `.gitignore` excludes `.env`, `.venv` and
`reports/`.

The fixture dataset is synthetic and can be deleted and regenerated at any time.

## Recovery

| Situation | Recovery |
| --- | --- |
| `reports/` lost or mixed | `make report`. Reports are derived data; the same code, configuration and dataset produce a byte-identical `report.json`. |
| A run was interrupted | `make status` shows `failed` or `cancelled`. Run `make report` again; a successful run replaces the status. |
| Fixture file altered or deleted | Restore `fixtures/synthetic_v1/` from version control. If that is not possible, `make fixtures` regenerates it from the seed, then `make verify-fixtures`. |
| `.venv` broken | `make reset && make setup` |
| `docs/assumptions.md` or `examples/` out of date | `make assumptions`, `make examples` |

Regenerating the fixture reproduces the committed content hashes on the environment
recorded in [validation-report.md](validation-report.md). On another platform or with other
library versions this is unverified: if the hashes differ, the dataset ID changes and the
figures in the README and examples no longer apply, so prefer restoring the committed files.

## Continuous integration

`.github/workflows/factor-investing-engine.yml` (in the repository root) installs the
pinned dependencies in a `python:3.9` container, then runs `make ci` in a second container
started with `--network none`. It has not been executed on GitHub; see the validation
report.
