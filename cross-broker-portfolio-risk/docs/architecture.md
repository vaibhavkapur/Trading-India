# Architecture

## Flow

```
read-only snapshots -> identity/valuation -> exposure aggregation -> scenario risk -> limits/report
```

One run takes a set of input documents and a configuration and produces one risk report.
Nothing is stored between runs.

```mermaid
flowchart TD
  M[scenario manifest] --> P[FixtureInputProvider]
  B[broker snapshots<br/>one per account] --> P
  I[instrument master] --> P
  Q[quote set] --> P
  X[sector map] --> P
  Y[daily closes CSV] --> P
  P -->|RiskInputs| ENG[RiskEngine.run]
  CFG[risk config + stress library] --> ENG
  ENG --> C[consolidate]
  C --> V[value_positions]
  V --> E[aggregate_exposure]
  V --> S[run_scenario x N]
  E --> REC{reconcile}
  S --> REC
  REC -->|mismatch| ERR[INTERNAL_INCONSISTENCY]
  REC --> L[evaluate_limits]
  E --> H[historical_risk]
  L --> R[build_report]
  H --> R
  R --> OUT[cbpr.risk_report.v1 JSON]
```

## Layers

| Layer | Package | Rule |
|---|---|---|
| Domain | `cross_broker_risk.domain` | Pure functions over frozen dataclasses. No I/O, no clock, no environment. Standard library plus NumPy (historical metrics only). |
| Adapters | `cross_broker_risk.adapters` | Everything that touches the outside: wire schemas (Pydantic), files, Polars, the reused pricer. |
| Services | `cross_broker_risk.services` | Orchestration, report assembly, CLI, HTTP API, settings, logging and metrics. |

Dependencies point inward: services use adapters and domain; adapters use domain; the
domain uses neither.

### Domain modules

| Module | Milestone | Responsibility |
|---|---|---|
| `models.py` | | `Position`, `Valuation`, `RiskExposure`, `StressScenario`, `LimitBreach` and supporting types |
| `consolidation.py` | M1 | Per-account coverage; holdings, pledged collateral, cash positions, futures and options as distinct kinds; quantity normalised to lots; rejects with reasons |
| `valuation.py` | M2 | Price selection, age and staleness, bid-ask uncertainty, notional, market value, delta exposure |
| `options.py` | M2 | Time to expiry, implied-volatility solve, the `OptionModel` protocol |
| `exposure.py` | M3 | Gross, net, contract netting, delta by underlying and sector, concentration shares |
| `stress.py` | M3 | Deterministic spot and volatility shocks; full option revaluation |
| `limits.py` | M3 | Limit checks with `OK`, `BREACH` and `INDETERMINATE` |
| `historical.py` | M4 | Historical-simulation VaR and expected shortfall with data requirements |
| `money.py` | | Paise quantisation with banker's rounding |

### Adapters

| Module | Responsibility |
|---|---|
| `contracts.py` | Versioned wire models and `parse_document`. Strict types, unknown fields rejected, money as decimal strings, timestamps timezone-aware. |
| `fixture_provider.py` | Reads a scenario manifest and the documents it names from the fixture root. Records provenance and sha256 of every document. |
| `history.py` | Loads daily closes and aligns returns across underlyings (Polars). |
| `option_model.py` | Wraps `stress_testing_platform.pricing.value_european_option` behind `OptionModel`. |

### Services

| Module | Responsibility |
|---|---|
| `pipeline.py` | `RiskEngine`: runs the stages, reconciles totals, emits metrics and one log line per run |
| `report.py` | M5: builds warnings, assumptions, the report id and the report document |
| `config.py` | Environment settings and versioned configuration files; mode gate |
| `api.py` | FastAPI app with GET routes only |
| `cli.py`, `render.py` | `report`, `demo` and `serve` commands; text rendering |
| `observability.py` | JSON logs with redaction; in-process counters, gauges and timings |

## Contracts

Every document carries a `schema_version`. A document with a different version is
rejected with `UNSUPPORTED_SCHEMA_VERSION`; anything else wrong with it is
`INVALID_INPUT`. Validation messages name the field, never the value.

| Document | Version | Notes |
|---|---|---|
| Broker snapshot | `cbpr.broker_snapshot.v1` | One account: `holdings` (free and pledged quantity) and net `positions`. Carries `source`, `mode`, `as_of`, `ingested_at`, `status`, `scope`, `partial`. Each net position states its `quantity_unit` (`UNITS` or `LOTS`). |
| Instrument master | `cbpr.instrument_master.v1` | Exchange, segment, type, lot size, ISIN, underlying, expiry, strike, right. Derivatives must reference a cash or index underlying in the same master. |
| Quote set | `cbpr.quote_set.v1` | `last`, `bid`, `ask`, exchange and receive timestamps per instrument. |
| Sector map | `cbpr.sector_map.v1` | Underlying economic key to sector. |
| Scenario manifest | `cbpr.scenario_manifest.v1` | Valuation time, expected accounts, and the files to read. |
| Stress library | `cbpr.stress_library.v1` | Named, versioned scenarios: default, per-sector and per-underlying spot shocks and a volatility shift. |
| Risk config | `cbpr.risk_config.v1` | Freshness thresholds, rate, limits, historical settings, input bounds. |
| Risk report | `cbpr.risk_report.v1` | Output. |

The snapshot contract is this project's normalised format. A broker adapter would map a
broker's payload into it; no such mapping exists or has been checked against a real API.

### Identity

- `instrument_id` is a canonical string such as `NSE:EQ:SYNBANK` or
  `NSE:OPT:SYN50:2026-12-29:24500:CE`.
- `economic_key` decides what may net: `EQ:<ISIN>` for cash equity (so NSE and BSE
  listings of one share are equivalent), `IDX:<symbol>` for an index, and the
  `instrument_id` itself for a derivative.
- An account is `<broker>:<alias>`. The alias is a user-chosen label, constrained by
  pattern; real client ids must never be used.
- `position_id` is `<account>/<kind>/<instrument_id>` and is stable across runs.
- `report_id` is `rr-` plus 16 hex characters of a sha256 over the engine version, schema
  version, scenario id, valuation time, configuration hash, stress library hash and the
  hash of every input document. The same inputs always give the same id.

### Error codes

Boundary categories, which stop a run or remove an account:

| Code | Meaning |
|---|---|
| `INVALID_INPUT` | Document fails validation, belongs to another account, or is out of bounds |
| `UNSUPPORTED_SCHEMA_VERSION` | Recognisable document with a version this build does not read |
| `CAPABILITY_MISSING` | Requested mode or feature is not implemented |
| `STALE_INPUT` | Input too old to use for the requested metric |
| `PERMISSION_DENIED` | Source refused access |
| `SOURCE_UNAVAILABLE` | Source or file could not be reached |
| `CONFIG_INVALID` | Settings or configuration file unusable |
| `INTERNAL_INCONSISTENCY` | Totals failed reconciliation; no report is issued |

Diagnostics carried inside a report: `ACCOUNT_PARTIAL`, `SNAPSHOT_STALE`,
`UNKNOWN_INSTRUMENT`, `UNSUPPORTED_INSTRUMENT`, `LOT_QUANTITY_MISMATCH`,
`MULTIPLIER_MISMATCH`, `INSTRUMENT_EXPIRED`, `PRICE_MISSING`, `PRICE_STALE`,
`UNDERLYING_PRICE_MISSING`, `UNDERLYING_PRICE_STALE`, `UNCERTAINTY_UNKNOWN`,
`GREEKS_UNAVAILABLE`, `SECTOR_UNCLASSIFIED`, `INSUFFICIENT_HISTORY`.

## Failure handling

Failure handling is deliberately asymmetric.

**One account's problem degrades the report.** A snapshot that is missing, unreadable,
the wrong version, for a different account, from another mode, reported unavailable by
the source, dated after the valuation time, or over the line limit marks that account
`MISSING`. The remaining accounts are aggregated and the report is `PARTIAL`.

**A shared reference problem stops the run.** Without a valid manifest, instrument
master, quote set, sector map or (when named) price history, no number can be trusted, so
the provider raises and no report is produced.

**One position's problem removes that position.** A line that cannot be identified or
whose quantity cannot be normalised is rejected. A position with no usable price is kept
in the report as unvalued with every amount `null`, and is left out of every total. Both
make the report `PARTIAL`.

**Staleness does not remove anything.** A stale price or snapshot is used and flagged.
It is reported under `freshness` and in `warnings`, and does not change `completeness`,
which is about coverage. Read both fields.

**Limits never pass on incomplete data.** A check is `OK` only if the metric is within
its threshold and the data is complete. Within threshold on partial data is
`INDETERMINATE`. A breach on partial data is still `BREACH`, marked
`evaluated_on_partial_data`.

**Totals must reconcile.** Before a report is built, the engine checks that contract
groups sum to gross notional, accounts sum to net notional, underlyings sum to net delta
exposure, and each scenario's position P&L sums to its total. All arithmetic is exact
decimal, so any difference is a defect and raises `INTERNAL_INCONSISTENCY`.

## Determinism

The report contains no wall-clock time. The valuation time comes from the manifest.
Rerunning, or restarting the process and rerunning, yields byte-identical JSON; this is
tested. Money is `Decimal` quantised to paise. Floating point is used only inside the
option model and the historical metrics, and those results are quantised before they
enter money (implied volatility and delta to 6 dp, unit option price to 4 dp).

## Reuse

The option pricer is imported from the existing `Trading-Risk/stress-testing-platform`
package at a pinned commit, through `adapters/option_model.py`. Nothing else from that
repository is used, and none of its code is copied. The reasons, the licence position and
what was rejected are in [assumptions.md](assumptions.md#reuse-decision).
`tests/contract/test_option_model_contract.py` pins the behaviour relied on.

## Observability

- **Logs**: JSON lines on stderr. One `risk_report_generated` or `risk_report_failed`
  event per run with a correlation id, report id, counts and duration. Field names that
  suggest an identifier or credential are redacted. Account aliases are never logged.
- **Metrics** (in process, exported at `GET /metrics`): `risk_reports_total{outcome}`,
  `risk_report_failures_total{code}`, `positions_total{outcome}`,
  `report_warnings_total{code}`, `reconciliation_failures_total`,
  `http_requests_total{path,status}`, gauges `source_coverage_ratio` and
  `stale_price_positions`, and timings for report and request duration.

## Extension points

These are not implemented. They mark where future work would attach.

- **A credentialed broker provider** would be a new adapter producing the same
  `RiskInputs`. It needs its own mode, credentials from the environment, timeouts, bounded
  retries and rate limits, and it must be read-only. `load_settings` currently refuses
  every mode except `fixture`, and that gate should only open per mode, deliberately.
- **Persistence** (PostgreSQL in the target stack) would store reports keyed by
  `report_id`, which is already deterministic and safe to upsert.
- **Other option models** implement the `OptionModel` protocol.
