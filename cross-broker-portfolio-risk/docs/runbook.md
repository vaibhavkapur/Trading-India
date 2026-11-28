# Runbook

Fixture mode only. There is nothing to deploy and no external service to operate; this
runbook covers running, configuring and diagnosing the engine on a developer machine.

## Setup

```sh
make setup
```

Creates `.venv` with the system `python3` and installs the exact versions in
`requirements.lock`, then the project itself. This is the only step that needs the
network: PyPI, and `github.com` for the pinned `stress-testing-platform` dependency.

Validated on Python 3.9.6, macOS arm64. To use another interpreter:
`make setup PYTHON=python3.12`. Other interpreters have not been tested, and
`requirements.lock` would need regenerating (`make lock`) for a different Python.

## Targets

| Target | What it does | Network |
|---|---|---|
| `make lint` | ruff check, ruff format check, mypy, bandit, secret scan | no |
| `make format` | apply formatting and safe lint fixes | no |
| `make test` | `tests/unit` and `tests/contract` | no |
| `make integration-test` | `tests/integration` and `tests/scenarios` | no |
| `make demo` | text walkthrough of `baseline`, then `degraded` | no |
| `make report` | risk reports, `assumptions.json`, `benchmark.json`, validation report into `reports/`; non-zero exit if any check fails | no |
| `make serve` | read-only API on `127.0.0.1:8029` | no |
| `make fixtures` | regenerate `fixtures/` from `scripts/generate_fixtures.py` | no |
| `make examples` | refresh `examples/risk_report.*.json` | no |
| `make benchmark` | print timing observations | no |
| `make audit` | `pip-audit` against a vulnerability database, from a separate `.venv-audit`; exits non-zero when advisories are found | yes |
| `make ci` | lint, test, integration-test, report | no |

## Configuration

Process settings come from the environment. Names and defaults are in `.env.example`.
The application does not read a `.env` file itself.

| Variable | Default | Notes |
|---|---|---|
| `TRADING_MODE` | `fixture` | Any other known mode exits with `CAPABILITY_MISSING`. An unknown value exits with `CONFIG_INVALID`. |
| `CBPR_FIXTURE_ROOT` | `fixtures` | Root for scenario manifests and the files they name |
| `CBPR_CONFIG_PATH` | `config/risk-config.v1.json` | Thresholds, limits, historical settings, input bounds |
| `CBPR_STRESS_LIBRARY_PATH` | `config/stress-scenarios.v1.json` | Stress scenarios |
| `CBPR_API_HOST` | `127.0.0.1` | See [API](#api) before changing |
| `CBPR_API_PORT` | `8029` | |
| `CBPR_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

Risk settings live in `config/risk-config.v1.json`. Changing any value changes the
configuration hash and therefore every `report_id`. The risk-free rate there (`0.065`) is
a placeholder assumption, not a sourced market rate.

## CLI

```sh
.venv/bin/python -m cross_broker_risk report --scenario baseline --out reports
.venv/bin/python -m cross_broker_risk demo            # baseline then degraded
.venv/bin/python -m cross_broker_risk demo degraded   # one scenario
.venv/bin/python -m cross_broker_risk serve
```

Exit status 0 on success, including a `PARTIAL` report: a partial report is a valid
result that says so. Exit status 2 with `error [CODE]: message` on stderr when no report
could be produced.

## API

All routes are GET. There is no authentication, so the service binds to loopback. Do not
bind it to another interface: it has no access control, and its HTTP stack has open
advisories on Python 3.9 (see [Dependency advisories](#dependency-advisories)).

| Route | Returns |
|---|---|
| `/healthz` | status, mode, engine version, config id, option model, scenario count, `write_capabilities: []` |
| `/v1/scenarios` | available scenario ids |
| `/v1/risk-report?scenario=<id>` | the risk report; header `X-Report-Completeness: COMPLETE` or `PARTIAL` |
| `/metrics` | counters, gauges and timings as JSON |

Send `X-Correlation-ID` (8 to 64 letters, digits or hyphens) to tag a request; otherwise
one is generated. It is echoed on the response and written to the log.

| HTTP status | Engine code |
|---|---|
| 200 | report produced (check the completeness header) |
| 400 | `INVALID_INPUT` |
| 403 | `PERMISSION_DENIED` |
| 404 | unknown scenario or route |
| 405 | any non-GET method |
| 409 | `STALE_INPUT` |
| 422 | `UNSUPPORTED_SCHEMA_VERSION`, or a malformed query parameter |
| 500 | `CONFIG_INVALID`, `INTERNAL_INCONSISTENCY` |
| 501 | `CAPABILITY_MISSING` |
| 503 | `SOURCE_UNAVAILABLE` |

## Reading a report

Check these first, in order:

1. `completeness.status`. If `PARTIAL`, `completeness.reasons` lists each cause with its
   scope. Totals cover only what was included.
2. `freshness`. Stale prices and snapshots are used, not dropped, so a `COMPLETE` report
   can still rest on old data.
3. `warnings`. Each has a code, a scope and whether it affects completeness.
4. `limits.summary`. `INDETERMINATE` means the data was not good enough to say `OK`.

### Warning and reason codes

| Code | Scope | Meaning | What to do |
|---|---|---|---|
| `SOURCE_UNAVAILABLE` | account | Snapshot file or source missing | Restore the source and rerun; do not read totals as the whole portfolio |
| `PERMISSION_DENIED` | account | Source refused access | Fix access at the source |
| `INVALID_INPUT` | account | Snapshot failed validation, belongs to another account, is post-dated or too large | Inspect the snapshot against `cbpr.broker_snapshot.v1` |
| `UNSUPPORTED_SCHEMA_VERSION` | account | Snapshot is a different schema version | Convert it or upgrade the engine |
| `CAPABILITY_MISSING` | account | Snapshot produced in another mode | Do not mix modes in one run |
| `ACCOUNT_PARTIAL` | account | Only some sections were supplied | Supply both `holdings` and `positions` |
| `SNAPSHOT_STALE` | account | Positions older than `snapshot_stale_after_seconds` | Refresh the snapshot |
| `UNKNOWN_INSTRUMENT` | line | Instrument not in the master | Update the master; the line is excluded |
| `UNSUPPORTED_INSTRUMENT` | line | Index as a position, or a non-equity holding | Correct the source mapping |
| `MULTIPLIER_MISMATCH` | line | Broker lot size differs from the master | Resolve which is right for the trade date; the line is excluded |
| `LOT_QUANTITY_MISMATCH` | line | Units are not a whole number of lots | Check the quantity unit of the source |
| `PRICE_MISSING`, `UNDERLYING_PRICE_MISSING` | position | No usable price | Position is unvalued and excluded from totals |
| `INSTRUMENT_EXPIRED` | position | Valuation time is at or after expiry | Remove the expired contract from the snapshot |
| `PRICE_STALE`, `UNDERLYING_PRICE_STALE` | position | Price older than `quote_stale_after_seconds` | Refresh quotes; value shown uses the old price |
| `GREEKS_UNAVAILABLE` | position | Implied volatility could not be solved from the premium | Position is unvalued and excluded from totals; check the premium and spot |
| `UNCERTAINTY_UNKNOWN` | position flag | No two-sided quote, so no bid-ask uncertainty | Informational; the amount is unknown, not zero |
| `SECTOR_UNCLASSIFIED` | underlying | No sector mapping | Add it to the sector map; reported under `UNCLASSIFIED` |
| `INSUFFICIENT_HISTORY`, `STALE_INPUT` | historical_risk | Too few aligned returns, a missing series, or history too old | Historical metrics are omitted; other figures are unaffected |

### Run failures

| Symptom | Cause | Action |
|---|---|---|
| `error [CAPABILITY_MISSING]` at start | `TRADING_MODE` is not `fixture` | Unset it or set `fixture`; other modes do not exist yet |
| `error [CONFIG_INVALID]` | Bad environment value or configuration file | Compare with `.env.example` and the schema in `adapters/contracts.py` |
| `error [SOURCE_UNAVAILABLE]: unknown scenario` | No `fixtures/scenarios/<id>/manifest.json` | `GET /v1/scenarios` or list the directory |
| `error [SOURCE_UNAVAILABLE]: ...: file not found` | Manifest names a missing reference file | Restore it or run `make fixtures` |
| `error [INVALID_INPUT]` naming a reference file | Master, quotes, sectors or history failed validation | Fix the file; the message names the field |
| `error [INTERNAL_INCONSISTENCY]` | Totals did not reconcile | A defect. Keep the inputs and report it; do not use partial output |

## Logs and metrics

Logs are JSON lines on stderr:

```json
{"completeness": "PARTIAL", "correlation_id": "…", "duration_ms": 2.1, "event": "risk_report_generated", "level": "INFO", "limit_breaches": 2, "positions_rejected": 0, "positions_unvalued": 0, "positions_valued": 9, "report_id": "rr-0807248b57a057fe", "scenario_id": "degraded", "sources_complete": 2, "sources_expected": 3, "ts": "…", "warning_count": 2}
```

Useful signals: `risk_reports_total{outcome="partial"|"failed"}`, the
`source_coverage_ratio` gauge, `report_warnings_total{code}` and
`reconciliation_failures_total`, which should always be zero. Metrics are per process and
reset on restart.

## Reset, data deletion and recovery

The engine keeps no state. There is no database, queue or cache to repair.

| Need | Action |
|---|---|
| Remove generated output | `make clean` deletes `reports/`, the audit environment and tool caches |
| Reset the environment | Delete `.venv` and run `make setup` |
| Restore fixtures or examples | `make fixtures`, `make examples` |
| Recover from a failed or interrupted run | Run it again. Runs are independent and deterministic: the same inputs give the same report and `report_id` |
| Delete data | Generated reports live only in `reports/` and contain synthetic data. Nothing is written elsewhere, and logs go to stderr only |

There are no opt-in broker checks, so no rate limits or host allowlists apply yet. Any
future credentialed check must enforce both and stay out of the default test targets.

## Changing fixtures or expected results

1. Edit `scripts/generate_fixtures.py`, then `make fixtures`. A contract test fails if
   the committed fixtures differ from the generator's output.
2. Rederive `fixtures/expected/*.json`. Linear figures are hand arithmetic; option
   figures come from `tests/support/reference.py`. Do not paste the engine's output into
   the expected files: they exist to be independent of it.
3. `make examples`, then update the numbers in `examples/README.md`.
4. `make ci`.

## Dependencies

- `requirements.lock` pins every installed distribution. `make report` fails if the
  environment drifts from it. Hashes are not pinned.
- `stress-testing-platform` is installed from a pinned commit of
  `github.com/vaibhavkapur/Trading-Risk`. To move the pin, change the commit in
  `pyproject.toml` and `requirements.lock`, reinstall, and run `make test`: the option
  model contract tests must still pass.

### Dependency advisories

`make audit` was run on 2026-11-28 (pip-audit 2.9.0, PyPI advisory database) against the
installed environment. It installs pip-audit into a separate `.venv-audit` so the pinned
environment is not altered. It reported 23 known vulnerabilities in 7 packages:

| Package | Installed | Advisories | First fixed in | Used by |
|---|---|---:|---|---|
| starlette | 0.49.3 | 5 | 1.0.1 to 1.3.1 | the HTTP API (runtime) |
| anyio | 4.12.1 | 2 | 4.14.2 | the HTTP API (runtime) |
| urllib3 | 2.6.3 | 5 | 2.7.0 to 2.8.0 | development tools only |
| requests | 2.32.5 | 1 | 2.33.0 | development tools only |
| pytest | 8.4.2 | 1 | 9.0.3 | tests only |
| pip | 26.0.1 | 4 | 26.1 to 26.2 | installation only |
| setuptools | 58.0.4 | 5 | 65.5.1 to 84.1.0 | installation only (not in the lock) |

The two project packages (this one and `stress-testing-platform`) are not on PyPI and
were not audited.

None of these can be fixed in place: apart from setuptools, each installed version is the
newest release that supports Python 3.9. The remediation is to move the project to
Python 3.10 or later, regenerate the lock and rerun `make ci` and `make audit`. That has
not been done because only Python 3.9.6 is available on the machine used.

Until then: keep the API on loopback, do not put it behind a proxy or on a shared host,
and treat the advisory list as growing. The individual advisories have not been assessed
for whether this code reaches the affected paths.

## Security notes

- No credentials exist in this project. If a credentialed adapter is added, secrets must
  come from the environment or a secret manager, never from files in this tree.
- `make lint` runs `scripts/secret_scan.py`: every default `detect-secrets` plugin, a
  PAN-shaped identifier check, and a check that fixtures and examples contain only the
  synthetic `INE0SYN…` ISINs. Lines carrying a sha256, a report id or the pinned git
  commit are exempt from the hex-entropy plugin only.
- Input files are bounded (`max_input_file_bytes`, `max_positions_per_snapshot`), paths in
  a manifest must stay under the fixture root, and scenario ids are pattern-checked
  before they are used in a path.
- Never place real holdings, account identifiers, broker responses or licensed market
  data in `fixtures/`, `examples/` or `reports/`.

## Troubleshooting

| Symptom | Explanation |
|---|---|
| `make setup` fails cloning the Trading-Risk dependency | Needs `git` and access to `github.com`. The repository is public. |
| `ModuleNotFoundError: cross_broker_risk` | Run through `.venv/bin/python`, or rerun `make setup` |
| A contract test says fixtures are out of date | Run `make fixtures`, review the diff |
| A scenario test says an example report is out of date | Run `make examples` |
| `make report` fails on "dependency pins" | The environment differs from `requirements.lock`; rerun `make setup` |
| Tiny differences in historical metrics on another platform | Those metrics are floating point; they are compared to an independent recomputation within half a paisa, not bit-for-bit |
