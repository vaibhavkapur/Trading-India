# Validation report

Date: 2026-11-28. Scope: the fixture-mode MVP in this directory.

**Summary.** Every offline gate passes locally on one machine. Two things do not pass or
were not done: the full dependency audit fails (13 known advisories, all in development
tools, none fixable on Python 3.9), and the GitHub Actions workflow has never been
executed. No broker, exchange, vendor or regulatory source was contacted or checked.

Redaction: the project handles no credentials, account data or personal data, so nothing
needed removing. Local user and directory names are left out.

## Environment

| Item | Value |
| --- | --- |
| Interpreter | CPython 3.9.6 (the only Python on the machine; out of security support) |
| Platform | macOS 26.5.1, arm64 |
| Runtime libraries | polars 1.36.1, duckdb 1.4.5, numpy 2.0.2, tomli 2.5.0 |
| Tools | pytest 8.4.2, hypothesis 6.141.1, ruff 0.17.6, mypy 1.19.1, detect-secrets 1.5.0, pip-audit 2.9.0 |
| Dataset | `syn-in-eq-3deb5199f0ad`, seed 20261128, 80 instruments, 1,511 sessions, 117,476 price rows, 2,551 fundamentals rows |
| Configuration | `config/baseline.toml`, SHA-256 `e75d7769d70db2bfeaf311c2d5dcddf07934d0c549ee31b0c7897ff9c874bf4b` |
| Settings | `TRADING_MODE=fixture`, `PYTHONHASHSEED=0`, `POLARS_MAX_THREADS=4` |

## Gates run

`make ci` runs the first eight rows in order and stops at the first failure.

| Gate | Command | Result |
| --- | --- | --- |
| Lint | `ruff check src tests scripts examples` | Pass |
| Formatting | `ruff format --check` | Pass, 62 files |
| Types | `mypy` (untyped definitions disallowed) | Pass, 35 source files |
| Assumptions document in sync | `make check-assumptions` | Pass |
| Unit, contract and scenario tests | `make test` | Pass: 231 unit, 119 contract, 17 scenario |
| Integration tests | `make integration-test` | Pass: 25, each a real CLI process |
| Fixture reproducibility | `make verify-fixtures` | Pass: all five tables regenerate from the seed to the committed content hashes |
| Secret scan | `make secret-scan` | Pass: no findings. Content hashes in JSON files are allowlisted line by line and counted in the output. A planted access key and a PAN-shaped string were both detected, then removed. |
| Demo | `make demo` | Exit 0; five scenario checks and five failure scenarios pass |
| Report | `make report` | Exit 0; outputs written; status `succeeded` |
| Runtime dependency audit | `make audit-runtime` | Pass: no known vulnerabilities in the five runtime pins |
| Full dependency audit | `make audit` | **Fail**: 13 advisories in 5 packages (below) |

### Clean-copy check

The project was copied without `.venv`, `reports/`, caches or build output, a fresh
environment was installed from `requirements.lock` in a single `make setup`, and `make ci`
was run in the copy. Result: pass, with the same test counts and the same report hash as
the working tree. The copy lived inside the project's ignored `build/` directory with an
environment named `venv-clean` (`make setup VENV=venv-clean`). The first attempt failed at
the secret scan, which scanned the packages installed in that differently named
environment; the scanner now skips any top-level virtual environment and lists it in its
output.

This is a copy on the same machine. A clone on another machine, operating system or Python
version has not been tried.

### Scenarios required by the plan

| Scenario | Where it is checked | Evidence on the fixture |
| --- | --- | --- |
| Restated fundamental not used before release | `tests/scenarios`, report check | `SYN-EQ-0001`'s March-2021 restatement, released 2021-09-20, is absent from every signal up to 2021-08-31 and present from 2021-09-30. No observation in the run has `available_at` after its decision time. |
| Weights sum correctly with caps | `tests/scenarios`, `tests/unit/test_portfolio.py`, report check | All 60 portfolios sum to exactly 1,000,000 ppm; no name above 8%, no sector above 20%. |
| Rank invariant to valid unit rescaling | `tests/scenarios`, report check | Ranks are identical after rescaling each descriptor's units, on ten signal dates. |
| Costs and turnover reconciled | `tests/scenarios`, `tests/unit/test_simulation.py`, report check | Initial capital + price P&L − costs = final NAV to the paisa; every rebalance ledger balances; attribution residual is zero. |
| Missing values handled by documented policy | `tests/scenarios`, report check | Missing descriptors carry a reason code and a null value; `SYN-EQ-0078` (no fundamentals) is never held; imputed groups are flagged. |

The scenario tests also corrupt the evidence and assert that the checks then fail.

### Failure scenarios

The first five are run in-process by `make demo` and `make report` (with `live_read_only`
as the mode). All ten are run as separate CLI processes by the integration tests, which
assert the exit code and the failed `status.json`.

| Request | Refused with | Exit |
| --- | --- | --- |
| Decision time moved before the close a signal reads | `LOOKAHEAD_VIOLATION` | 17 |
| Ten names under an 8% name cap | `INFEASIBLE_CONSTRAINTS` | 18 |
| `TRADING_MODE` of `paper`, `sandbox` or `live_read_only` | `MISSING_CAPABILITY` | 13 |
| Dataset not declared synthetic | `PERMISSION_DENIED` | 15 |
| A closing price altered after the manifest was written | `INVALID_INPUT` | 10 |
| Fixture directory or table missing | `SOURCE_UNAVAILABLE` | 16 |
| Unsupported input schema version | `SCHEMA_MISMATCH` | 11 |
| Prices end before the calendar | `STALE_INPUT` | 14 |
| Invalid configuration value | `CONFIG_INVALID` | 12 |
| Deadline shorter than the run | `DEADLINE_EXCEEDED` | 20 |

## Results observed

Simulation from 2020-01-01 to 2024-12-31, 60 monthly rebalances, INR 100,000,000.00 of
starting capital. The dataset has factor premia planted by its generator; these figures are
properties of that generator.

| Series | Total return | Annualised | Volatility | Max drawdown |
| --- | --- | --- | --- | --- |
| Strategy, net of costs | 95.69% | 14.51% | 16.92% | -28.54% |
| Strategy, zero costs | 103.89% | 15.46% | 16.92% | -28.50% |
| Benchmark `SYNCAP_TR` | 83.37% | 13.01% | 18.57% | -32.89% |
| Equal-weight universe, zero costs | 80.10% | 12.60% | 17.45% | -31.46% |

- Final NAV INR 195,689,368.03. Costs INR 6,083,936.32 on 1,285 trades, 24.7 bps of traded
  value. Mean one-way turnover 13.24%. Against the benchmark: tracking error 6.53%,
  information ratio 0.16, beta 0.85.
- Constraints over the 60 rebalances: name cap binding in 60, sector cap in 18, turnover
  cap in 25, turnover cap relaxed to cure a hard cap in 0.
- Walk-forward test years, baseline against benchmark: 2022, 2.26% against 4.67%; 2023,
  17.47% against 33.28%; 2024, 10.64% against 2.95%. Stitched: baseline 32.90%, variant
  selected on training data 45.49%, benchmark 43.62%. The baseline trails the benchmark out
  of sample in two of three years, and the selected variant's stitched figure ignores the
  cost of switching variants.
- Sensitivity, full-period total return: baseline 95.69%; costs doubled 87.76%; turnover
  cap 10% 95.83%; no retention buffer 98.04%; top 30 98.96%; top 15 100.45%; turnover
  uncapped 101.60%; no winsorisation 103.21%; universe-wide z-scores 110.90%; equal
  weighted 113.08%. Every variant except doubled costs returned more than the baseline.

Report ID `rpt_e2f459ba6c3587c8`; SHA-256 of `report.json`
`ac7a06ba19a5b2d4b1e8609256857fe8c891af219e02d12195c829579b320749`. The hash was the same in
every run made for this report, including the clean copy.

## Numerical and performance evidence

Workload: one `report` run is 11 full simulations (baseline, zero-cost and nine sensitivity
variants) over 1,511 sessions and 80 instruments: 660 rebalances and 14,963 simulated
trades, plus the scenario checks, failure scenarios and file export. Seed 20261128.
Environment as above; wall-clock seconds on a machine that was doing other work.

| Measure (5 consecutive runs) | Min | Median | Max |
| --- | --- | --- | --- |
| Whole run, seconds | 2.44 | 2.59 | 3.10 |
| All simulations | 1.49 | 1.66 | 1.92 |
| Portfolio construction (660 calls) | 0.37 | 0.43 | 0.50 |
| Ranking (180 calls) | 0.34 | 0.41 | 0.52 |
| Point-in-time fundamentals query (61 calls) | 0.31 | 0.33 | 0.35 |
| Factor computation (61 calls) | 0.20 | 0.20 | 0.22 |
| Execution (660 calls) | 0.17 | 0.19 | 0.21 |
| Report building and checks | 0.76 | 0.87 | 1.08 |

`make ci` took about 51 seconds, of which the integration tests took 35.

These are observations on one laptop, not targets. No performance target or service level
is set: there is no second environment to compare with and no production workload to size
against. `run_metadata.json` records the same timers for every run.

Numerical checks: money is integer paise and weights integer ppm, so the reconciliation
checks are exact equalities, not tolerances. Floating-point steps (returns, z-scores,
winsorisation, water-filling) are checked in unit tests against small hand-computed cases
and property tests. Two runs produce byte-identical
`report.json` and `report.md` (asserted by an integration test).

## Dependency audit

`pip-audit` 2.9.0 against the PyPI advisory database on 2026-11-28.

Runtime pins (`requirements-runtime.lock`: duckdb, numpy, polars, polars-runtime-32, tomli):
no known vulnerabilities.

All pins (`requirements.lock`): 13 advisories in 5 packages. None is imported by the
engine; they are installed for testing, secret scanning and the audit itself. For each, the
pinned version is the newest that installs on Python 3.9, so there is nothing to upgrade to
on this interpreter.

| Package | Pinned | Used by | Advisories | First fixed in |
| --- | --- | --- | --- | --- |
| pytest | 8.4.2 | test runner | PYSEC-2026-1845 | 9.0.3 |
| msgpack | 1.1.2 | pip-audit's HTTP cache | PYSEC-2026-3625, GHSA-j586-36cw-2gc2 | 1.2.1, 1.2.3 |
| filelock | 3.19.1 | pip-audit's HTTP cache | PYSEC-2026-1375, PYSEC-2026-1374, GHSA-8mx5-7m5m-r77g, GHSA-69hj-f68j-2879 | 3.20.1, 3.20.3, 4.2.1 |
| requests | 2.32.5 | pip-audit, detect-secrets | PYSEC-2026-2275 | 2.33.0 |
| urllib3 | 2.6.3 | via requests | PYSEC-2026-142, PYSEC-2026-141, PYSEC-2026-4177, PYSEC-2026-4176, PYSEC-2026-4175 | 2.7.0, 2.8.0 |

The advisories concern temporary-directory and lock-file races on shared machines, parsing
of untrusted MessagePack data, and HTTP client behaviour. They matter most on a multi-user
or CI host. They are **open**, not accepted:
the fix is to move the project to a supported Python version, re-pin, and re-run this
report. That was not done here because no other interpreter is installed and installing one
was outside what was asked.

One finding was removed rather than left: pyarrow 21.0.0 (PYSEC-2026-113) was a runtime
dependency, used only to hand tables to DuckDB. DuckDB now reads the validated Parquet file
itself and the copy is compared row by row with the validated table, so pyarrow is no
longer needed or pinned. The report hash is unchanged by this.

## Not verified

| Item | State |
| --- | --- |
| GitHub Actions workflow `.github/workflows/factor-investing-engine.yml` | Written; **never executed**. It assumes a `python:3.9` container can install the pins and run `make ci` without network. |
| Any platform other than macOS arm64, any Python other than 3.9.6 | Not run. Fixture regeneration could differ in the last floating-point digit elsewhere; `make verify-fixtures` would report it. |
| Broker, exchange or vendor integration | **Not performed.** No adapter exists; no endpoint, entitlement, rate limit or usage term was checked. |
| Cost rates (brokerage, exchange charge, SEBI fee, GST, STT, stamp duty) | **Unverified** against any statute, exchange circular or broker schedule; illustrative values in the fixture. |
| Trading calendar, tick and lot sizes, filing-deadline conventions | **Unverified**; synthetic or assumed. See `assumptions.md`. |
| Existing repositories named in the plan for possible reuse | **Not inspected**; the lookup was not permitted in this environment. Nothing was reused. |
| Paper, sandbox, read-only or live modes | Not implemented; refused by design. |
| Real market data of any kind | Not used. Whether the methods behave sensibly on real data is untested. |
| Behaviour at larger scale (thousands of instruments, daily rebalancing) | Not measured. |
| Factor covariance and attribution with uncertainty (stretch goal) | Not started. |

## Defects found by the tests during the build

- The content hash of a table failed with an internal error on non-finite benchmark levels,
  before validation could reject them with `INVALID_INPUT`. Found by a contract test; fixed.
- A `report` run refused at settings time (for example an unimplemented `TRADING_MODE`)
  left an earlier `succeeded` status in place. Found by an integration test; fixed.
