# Runbook

How to set up, run, check, diagnose and reset the platform. Everything except `make
setup` and `make audit` works without a network.

## Setup

Requirements: Python 3.9 or later, `make`, about 200 MB for the virtual environment.

```sh
make setup
```

creates `.venv` and installs the exact versions in `requirements.lock`. To use another
directory or interpreter:

```sh
make VENV=.venv-py312 PYTHON=python3.12 setup
```

Pass the same `VENV=` to later targets. Without `make`, the equivalent is:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
export PYTHONPATH=src
.venv/bin/python -m equity_backtest --version
```

The package is run from `src/` through `PYTHONPATH`; it does not need to be installed.

## Make targets

| Target | What it does | Network |
| --- | --- | --- |
| `setup` | Create the environment from the lock file | yes |
| `lint` | `ruff check`, `ruff format --check`, `deps-check`, `secret-scan` | no |
| `format` | Apply `ruff format` and safe lint fixes | no |
| `test` | Unit, contract and scenario tests | no |
| `integration-test` | CLI end to end, golden fixture, DuckDB store, walk-forward, adapters, scripts | no |
| `ci` | `lint`, `test`, `integration-test` | no |
| `demo` | Generate fixtures, validate, run, verify, walk forward, print the report | no |
| `failure-demo` | Twelve deliberate failures, each checked for its error code and exit status | no |
| `example` | Run and verify a strategy written against the Python API | no |
| `report` | Write `reports/report.json` and `reports/report.md` | no |
| `bench` | Time the simulator on 8, 50 and 200 instruments; write `reports/benchmark.json` | no |
| `mutation-check` | Break twelve behaviours one at a time and confirm a test fails; write `reports/mutation.json` | no |
| `deps-check` | `pip check`, and the environment equals the lock file exactly | no |
| `secret-scan` | Pattern scan for credentials and stray `.env` files | no |
| `audit` | `pip-audit` on the lock file, in its own environment | yes |
| `clean` | Remove `data/`, `runs/`, `reports/` and caches | no |

## Modes and environment

There is one mode. It is the default and the only value accepted.

| Variable | Default | Meaning |
| --- | --- | --- |
| `TRADING_MODE` | `fixture` | `paper`, `sandbox` and `live_read_only` are refused with `PERMISSION_DENIED`; anything else is `CONFIG_INVALID`. Checked before any command does anything |
| `EBP_LOG_LEVEL` | `WARNING` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. Overridden by `--log-level` |
| `EBP_RUNS_DIR` | `runs` | Where `run` and `walk-forward` write when `--out` is not given |
| `EBP_DEBUG` | unset | `1` lets an unexpected internal error raise with its traceback |

[`.env.example`](../.env.example) lists these names. Nothing loads a `.env` file, and no
setting is a secret: the project has no credentials to configure.

## Commands

All commands print one JSON document on stdout (`show` prints Markdown) and log JSON
lines on stderr.

```sh
export PYTHONPATH=src
alias ebp='.venv/bin/python -m equity_backtest'
```

### Generate and check a dataset

```sh
ebp gen-fixtures --out data/synthetic            # seed 7, 2023-01-02 to 2024-12-31, 8 instruments
ebp gen-fixtures --out data/small --seed 3 --instruments 4 --end 2023-06-30
ebp gen-fixtures --out data/csv --format csv     # hand-editable; prices as rupee strings
ebp validate data/synthetic
```

`validate` loads the dataset, recomputes its content hash and reports coverage (expected,
present and missing bars, with each gap), publication lag and corrected bars. The default
dataset has content hash `sha256:141fd1dd…2e372`, one corrected bar (`FIX-EQ-0006` on
2023-11-24) and one gap (`FIX-EQ-0005`, four sessions in August 2023).

### Ask what was known at an instant

```sh
ebp pit-query data/synthetic --as-of 2023-11-24T10:15:00Z --instrument FIX-EQ-0006 --limit 1
ebp pit-query data/synthetic --as-of 2023-11-25T02:30:00Z --instrument FIX-EQ-0006 --limit 1
```

The first returns revision 0 of the bar for 24 November (close 1,496.65, volume
1,796,464). The second, at the instant the correction was published, returns revision 1
(close 1,496.60, volume 1,797,464). `--as-of` must carry an offset (`Z` or `+05:30`).
The query needs a Parquet dataset.

### Run a backtest

```sh
ebp run --config configs/demo.json
ebp run --config configs/demo.json --seed 5 --out /tmp/other-runs
ebp run --config configs/demo.json --dataset data/small
```

A relative `dataset` path in a configuration file is relative to that file. The output
names the run directory. Running the same inputs again gives the same `run_id` and
rewrites the same directory with identical tables.

### Verify a run

```sh
ebp verify runs/948141b144b29ab1
ebp verify runs/948141b144b29ab1 --dataset data/synthetic   # if the dataset has moved
```

Exit status `0` means a fresh run from the stored manifest matched on all nine checks.
Status `3` means it did not; the failed checks are listed on stdout and in the error on
stderr. A run of a strategy that is not built in cannot be rebuilt from the command line
(`MISSING_CAPABILITY`); verify it through the Python API as
[`examples/custom_strategy.py`](../examples/custom_strategy.py) does.

### Walk forward

```sh
ebp walk-forward --config configs/demo.json
```

Writes `runs/walk-forward-<hash>/walk_forward.json` and `.md`. With the demo
configuration: 5 folds of 180 training and 60 test sessions, 6 parameter combinations,
35 backtests.

### Read a report

```sh
ebp show runs/948141b144b29ab1
```

## Configuration

[`configs/demo.json`](../configs/demo.json) shows every section. Unknown keys are refused,
so a misspelt setting cannot silently fall back to a default.

| Key | Default | Meaning |
| --- | --- | --- |
| `dataset` | required | Dataset directory |
| `backtest.schema_version` | required | `"1.0.0"` |
| `backtest.start_date`, `end_date` | required | Window; must lie inside the calendar and the data |
| `backtest.initial_cash` | required | Rupees as a string or integer; a float is refused |
| `backtest.seed` | `0` | Seeds the slippage jitter and the strategy's generator |
| `backtest.strategy.name`, `params` | required | `equal_weight_hold` or `momentum_rotation` |
| `execution.fill_policy` | `next_open` | `next_open`, `next_close`, `next_ohlc4` |
| `execution.execution_lag_sessions` | `1` | At least 1 |
| `execution.slippage_bps` | `"0"` | Adverse move on every fill |
| `execution.slippage_jitter_bps` | `"0"` | Extra adverse move, drawn per fill from the seed |
| `execution.max_participation_rate` | `null` | Share of a session's volume, in (0, 1]; `null` is unlimited and is reported as a caveat |
| `execution.order_ttl_sessions` | `1` | Sessions an order keeps working |
| `costs.model` | `fee_schedule` | `fee_schedule` or `zero` (reported as a caveat) |
| `costs.product` | `DELIVERY` | Which fee schedules to select |
| `delisting.unknown_terminal_value` | `freeze` | `freeze` (carry at last mark, flagged) or `write_off` |
| `decision_delay_minutes` | `15` | Minutes after the close at which the strategy decides |
| `max_data_age_sessions` | `5` | A signal on older data is rejected as `STALE_DATA` |
| `risk_free_rate` | `"0"` | Annual, for Sharpe and Sortino |
| `periods_per_year` | `252` | Annualisation |
| `walk_forward.train_sessions`, `test_sessions` | required for `walk-forward` | Fold sizes |
| `walk_forward.step_sessions` | `test_sessions` | Distance between fold starts |
| `walk_forward.objective` | `sharpe` | `sharpe` or `total_return` |
| `walk_forward.param_grid` | required for `walk-forward` | Lists of values per strategy parameter |

## Reading the outputs

| File | Use it for |
| --- | --- |
| `runs/<run_id>/report.md` | A first read: results, P&L sources, benchmark, orders, data, caveats |
| `runs/<run_id>/report.json` | The same, machine-readable, with assumptions |
| `runs/<run_id>/metrics.json` | Metrics, benchmark comparison, diagnostics, reconciliation |
| `runs/<run_id>/manifest.json` | What the run was: configuration, hashes, versions, seed |
| `runs/<run_id>/tables/*.parquet` | Every signal, order, fill, ledger entry, equity row, rejection, corporate action and delisting |
| `runs/<run_id>/runtime.json` | Timings, counters, correlation id, environment |
| `runs/status/*.json` | Whether the last job of each kind succeeded |
| `reports/report.json`, `report.md` | The evidence report from `make report` |

Money fields ending in `_e4` are integers in units of 0.0001 rupee: `191062246400` is
19,106,224.64.

To look inside a run:

```sh
.venv/bin/python - <<'EOF'
import polars as pl
fills = pl.read_parquet("runs/948141b144b29ab1/tables/fills.parquet")
print(fills.group_by("instrument_id").agg(pl.len(), pl.col("charge_total_e4").sum()).sort("instrument_id"))
print(pl.read_parquet("runs/948141b144b29ab1/tables/orders.parquet")["status"].value_counts())
EOF
```

## Diagnosing failures

A refused command exits with status `2` and prints one line of JSON on stderr:

```json
{"error": {"code": "STALE_INPUT", "message": "…", "details": {…}}}
```

| Code | Usual cause | What to do |
| --- | --- | --- |
| `PERMISSION_DENIED` | `TRADING_MODE` or the configuration's `mode` is not `fixture` | Unset `TRADING_MODE`. No other mode exists |
| `CONFIG_INVALID` | Unknown key, bad value, float money, unknown strategy or parameter, window too short for one walk-forward fold | The message names the key; `details` lists what is allowed |
| `LOOKAHEAD_VIOLATION` | `execution_lag_sessions` below 1 | Use 1 or more. If it is raised during a run, that is a bug: keep the dataset and configuration |
| `SCHEMA_VERSION_MISMATCH` | A file written for another schema version | Regenerate fixtures with this build |
| `STALE_INPUT` | The window runs past the calendar's validity range, the data, or the fee schedules | Shorten the window or generate a dataset that covers it |
| `SOURCE_UNAVAILABLE` | A dataset directory, file or run directory is missing | Check the path; `make fixtures` recreates the demo dataset |
| `INVALID_INPUT` | A dataset breaks a rule, or its content no longer matches the hash in its manifest | `details` counts the problems by kind. Regenerate, or fix the file. A deliberately edited CSV fixture needs its `content_hash` updated, or removed, in `manifest.json` |
| `MISSING_CAPABILITY` | `pit-query` on a CSV-only dataset; verifying a custom strategy from the CLI; an unsupported corporate action in strict mode | Use Parquet; use the Python API; leave strict mode off to quarantine instead |
| `RECONCILIATION_FAILED` | The ledger and the fills disagree | A bug. Nothing is written. Keep the dataset and configuration |
| `VERIFICATION_FAILED` (status `3`) | The stored run does not match a fresh run | See below |
| `INTERNAL` (status `1`) | Unexpected error | Re-run with `EBP_DEBUG=1` for the traceback |

### A run does not verify

`verify` lists each check. Read them in order:

| Failed check | Meaning |
| --- | --- |
| `dataset_content_hash` | The dataset at that path is not the one the run used. The run is not repeated. Point `--dataset` at the right one or regenerate it with the same seed and options |
| `strategy_source_sha256` | The strategy's code has changed since the run |
| `engine_version`, `fill_model_version` | The simulator has changed since the run |
| `config_hash`, `run_id` | Follows from one of the above |
| `result_hash` | The same inputs gave a different result: non-determinism, or a dependency behaving differently. Compare `runtime.json` environments |
| `stored_tables_hash` | A Parquet table in the run directory was changed after it was written |
| `stored_metrics_hash` | `metrics.json` was changed after it was written |

### Results look incomplete

Check, in `metrics.json` under `diagnostics` and in the report's caveats:

| Symptom | Where to look |
| --- | --- |
| Fewer fills than orders | `orders_by_status`; the `orders` table's `reason` column (`EXPIRED`, `INSUFFICIENT_CASH`, `SUPERSEDED`, `CORPORATE_ACTION`, `DELISTED`, `RUN_ENDED`) |
| Positions smaller than targets | `order_sessions_limited_by_volume`, `orders_limited_by_cash` |
| Signals with no order | The `rejections` table (`NOT_TRADABLE`, `NO_VISIBLE_PRICE`, `STALE_DATA`, `NO_SESSION_LEFT`) |
| Flat stretches in equity | `stale_marks`, `data_coverage.gaps`, `sessions_without_any_bar` |
| A strategy reacting a day late | A bar published after the decision time: compare `available_at` with close + `decision_delay_minutes` |
| Equity includes an assumed value | `unresolved_delisted_value_e4`, and `final_equity_excluding_unresolved_e4` |

For a trace of what happened, run with `--log-level INFO` (or `DEBUG`) and filter stderr
by `correlation_id`, which also appears in `runtime.json` and the job status file.

## Reset, deletion and recovery

Everything generated lives in three directories, all ignored by git:

```sh
make clean            # removes data/, runs/, reports/ and caches
rm -rf .venv          # removes the environment
```

- **Regenerate the dataset**: `make fixtures`. The same seed and options give the same
  content hash, so existing runs still verify.
- **Recover a deleted run**: run its configuration again. The run directory is a function
  of its inputs. To recover a run from its manifest alone, copy `config` out of
  `manifest.json` into a file as the `backtest` section and add the `dataset` path.
- **Interrupted run**: every file is written under a temporary name and renamed into
  place, and `manifest.json` is written last. A run directory without a manifest is an
  interrupted write: `verify` refuses it with `SOURCE_UNAVAILABLE`, and the job status
  file says `FAILED`. Run the command again; it writes the same directory and completes
  it. Leftover `*.partial` files can be deleted.
- **Data deletion**: there is no database, cache or remote store. Deleting `data/`,
  `runs/` and `reports/` removes everything this project has written. No file contains
  personal or account data.

## Security checks

| Check | Command | Offline |
| --- | --- | --- |
| Lint with security rules (`ruff` `S`) | `make lint` | yes |
| Environment equals the lock file; no broken requirements | `make deps-check` | yes |
| Secret scan | `make secret-scan` | yes |
| Known advisories for pinned packages | `make audit` | no |

`make audit` ignores one advisory, `PYSEC-2026-1845`, on purpose. The reason and the
mitigation are in [`assumptions.md`](assumptions.md#dependencies).

## Broker and provider checks

None were performed, and none can be: there is no broker, exchange or vendor adapter in
this project. Any statement about a provider's behaviour would be unverified.
