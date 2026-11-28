# Architecture

This describes the engine as it is built: a single-process, offline batch pipeline over a
synthetic fixture dataset. Assumptions and their verification status are in
[assumptions.md](assumptions.md); operations are in [runbook.md](runbook.md).

## Pipeline

```mermaid
flowchart TD
    subgraph adapters
        FX[(fixtures/synthetic_v1<br/>Parquet tables, manifest, cost schedule)]
        FP[FixtureDataProvider<br/>validates on load, DuckDB point-in-time SQL]
        CS[cost schedule loader]
    end
    subgraph services
        MD[market_data<br/>calendar, price matrix]
        UN[universe<br/>UniverseSnapshot]
        FA[factors<br/>FactorObservationSet]
        RK[ranking<br/>RankingResult]
        PF[portfolio<br/>PortfolioWeights]
        SM[simulation<br/>Rebalance, NAV, Attribution]
        AN[analytics<br/>returns, drawdown, exposure]
        WF[walkforward<br/>folds, selection]
        RP[reporting<br/>report.json, report.md, tables]
    end
    FX --> FP --> MD
    FP --> FA
    MD --> UN --> RK
    MD --> FA --> RK --> PF --> SM --> AN --> WF --> RP
    CS --> SM
```

`services/pipeline.py` wires these together: it builds a `Context` (provider, calendar,
prices, benchmark, cost schedule, metrics), computes the monthly signals once, and runs one
simulation per configuration variant. `services/signals.py` caches the universe and factor
observations per signal date so that variants which only change ranking or portfolio
settings reuse them.

## Contracts

All five carry `schema_version` (currently `1.0.0`) and a stable ID derived from a hash of
their defining content, so the same inputs always give the same IDs. Each has a `validate`
method that runs where the object is produced. Definitions are in
`src/factor_engine/domain/contracts.py`.

| Contract | Stable ID is a hash of | Key fields | Validation |
| --- | --- | --- | --- |
| `FactorObservation` | dataset, factor, factor version, instrument, as-of | `value`, `unit`, `available_at`, `status`, `missing_reason`, `source` | `OK` rows have a finite value and `available_at <= as_of`; `MISSING` rows have a null value and a reason; a breach of the first is `LOOKAHEAD_VIOLATION` |
| `UniverseSnapshot` | dataset, as-of, rules, members | `members`, `sectors`, `exclusions` (every failing reason per instrument), `rules` | members are sorted, unique and disjoint from exclusions; every member has a sector; every exclusion has a reason |
| `PortfolioWeights` | universe snapshot, as-of, weights, cash, caps | `weights_ppm`, `cash_ppm`, `name_cap_ppm`, `sector_cap_ppm`, cap-exempt lists, `diagnostics` | weights are positive integers; weights plus cash equal exactly 1,000,000 ppm; caps hold except for listed exemptions |
| `Rebalance` | portfolio, execution date | NAV and cash before and after in paise, `trades` with itemised costs, `skipped` | execution is after the signal date; `notional = quantity * price`; `cash_post = cash_pre + sells - buys - costs` and is not negative; `nav_post = nav_pre - costs`; a ledger breach is `RECONCILIATION_BREAK` |
| `Attribution` | opening rebalance, period end | P&L by instrument and sector in paise, costs by component, benchmark return | instrument P&L sums to the NAV change with a residual of exactly zero paise |

Input tables have their own schema version and column contracts in
`src/factor_engine/domain/schemas.py`; the manifest records a row count and an
order-independent content hash for each table.

### Unknown values

A descriptor that cannot be computed is emitted with `status = MISSING`, a null value and
one of `NO_PRICE_ON_AS_OF`, `NO_FUNDAMENTALS_AVAILABLE`, `INCOMPLETE_TTM`,
`STALE_FUNDAMENTALS`, `NULL_INPUT`, `NON_POSITIVE_BOOK_EQUITY`, `NON_POSITIVE_MARKET_CAP`
or `INSUFFICIENT_PRICE_HISTORY`. Nothing is coerced to zero. The only imputation in the
pipeline is the documented one in ranking (below), and it is flagged per instrument.

## Rules

### Time

- Persisted timestamps are UTC. Data-frame columns are naive UTC and named `*_utc`; contract
  objects hold timezone-aware UTC datetimes.
- Session rules are in Asia/Kolkata (fixed +05:30). The decision time is 15:30 IST on the
  signal date, which is 10:00 UTC. Execution is at the close of the next session.
- Fundamentals rows keep `fiscal_period_end` (effective time), `published_at_utc` (source
  release time) and `ingested_at_utc`; observations keep `as_of_utc` and `available_at_utc`.

### Point-in-time fundamentals

The rule is one SQL statement, `PIT_FUNDAMENTALS_SQL` in
`src/factor_engine/adapters/fixture_provider.py`:

1. A row is usable at decision time `T` only if `available_at_utc <= T`.
2. `available_at_utc` is `published_at_utc`. If an original filing (revision 0) has no
   release time, it is estimated as the fiscal period end plus the fallback lag (60 days by
   default) plus one day, at 00:00 UTC, and the row is flagged `availability_estimated`.
3. A restatement (revision above 0) with no release time is never used.
4. Among usable rows for the same instrument and fiscal period, the most recently released
   one wins.

A price-based descriptor is available at the close it reads. Moving the decision time ahead
of that close is caught by the observation contract and fails the run.

### Factors (M1)

Seven descriptors in five groups, each with an ID, version, unit, formula and list of
missing reasons in `src/factor_engine/domain/factor_definitions.py`. Higher is always better.

| Group | Descriptor | Formula |
| --- | --- | --- |
| value | `earnings_yield` | trailing-four-quarter net profit / market cap |
| value | `book_to_price` | latest book equity / market cap |
| momentum | `momentum_12_1` | `close[t-21] / close[t-252] - 1` in sessions |
| quality | `return_on_equity` | trailing-four-quarter net profit / mean book equity of those quarters |
| quality | `low_leverage` | `-(total debt / book equity)` of the latest quarter |
| size | `small_size` | `-ln(market cap in INR)` |
| volatility | `low_volatility` | `-stdev(daily log returns) * sqrt(252)` over 252 sessions, at least 200 returns |

The trailing four quarters must be consecutive; a gap gives `INCOMPLETE_TTM`. Fundamentals
whose latest known quarter is more than 200 days old give `STALE_FUNDAMENTALS`.

### Eligibility (M1)

An instrument is in the universe on a date only if it passes all of: series is `EQ`; at
least 252 sessions since listing; a close on the signal date; close at least INR 20; median
daily traded value over 63 sessions at least INR 1 crore. Thresholds are configuration.

### Ranking (M2)

Across universe members, per signal date:

1. Winsorise each descriptor: the configured share of values in each tail (5%, rounded down
   to a whole count) is replaced by the nearest remaining observed value.
2. Z-score within sector. A sector with fewer than four values, or no dispersion, uses the
   universe-wide z-score for that descriptor.
3. Average the descriptor z-scores in each group and re-standardise the group score.
4. Composite is the weighted mean of group scores. **Missing-value policy:** at least three
   of the five group scores must be present. Missing groups are then set to 0.0, the
   neutral score, and listed in `imputed_groups`. With fewer than three the instrument is
   unranked with reason `INSUFFICIENT_FACTOR_COVERAGE` and cannot enter a portfolio.
5. Rank by composite, descending; composites equal to 12 decimal places tie and are ordered
   by instrument ID.

Every step is unchanged by a positive rescaling of a descriptor's units, which is what the
rescaling scenario test exercises.

### Portfolio construction (M3)

1. Select up to `top_n` names; current holdings ranked within `buffer_rank` are kept first.
2. Target weights proportional to a rank-linear (or equal) preference under a name cap and a
   sector cap, by two-level water-filling.
3. Turnover control: first clip any drifted holding back under its cap, then move from that
   portfolio towards the target as far as the one-way turnover cap allows. Hard caps
   outrank the turnover cap; if curing a cap breach alone needs more turnover than allowed,
   that is recorded as `turnover_cap_relaxed`.
4. Round to integer parts per million by largest remainder without crossing a cap.

One-way turnover is half the sum of absolute weight changes. Holdings with no price at
decision time are frozen at their current weight and listed as cap-exempt if above a cap.
If the caps cannot be met while fully invested, construction fails with
`INFEASIBLE_CONSTRAINTS` rather than quietly holding cash.

### Simulation and costs (M4)

- Positions are integer shares; cash and NAV are integer paise. Weights are converted to
  share counts at the execution close, rounded down to the lot size, holding back a cash
  reserve that is enlarged until the costs are covered and cash stays non-negative.
- Costs come from a dated schedule (`fixtures/synthetic_v1/cost_schedule.json`): brokerage,
  exchange transaction charge, SEBI fee, GST on those three, STT, stamp duty on buys and a
  flat slippage rate. Each component is rounded to whole paise per trade. The rates are
  illustrative and unverified.
- An instrument with no price on the execution day is not traded and the skip is recorded.
  Positions without a price are valued at their last close and counted as stale.
- Benchmarks: the fixture's synthetic cap-weighted index `SYNCAP_TR`, and a zero-cost
  equal-weight portfolio of the eligible universe.

### Analytics and walk-forward (M5)

- Returns, annualised return and volatility (252 sessions), Sharpe ratio with a zero
  risk-free rate, maximum drawdown with peak, trough and recovery dates, tracking error,
  information ratio, beta and correlation against the benchmark.
- Active factor exposure is the weight-averaged group score of the holdings minus the
  equal-weighted universe mean. A holding with no score for a group is reported as unscored
  weight, not assumed neutral.
- Sensitivity: nine variants of the baseline configuration, each a full simulation.
- Walk-forward: rolling folds of 24 training months and 12 test months. In each fold the
  variant with the best training-period information ratio is selected, then its test-period
  result is reported next to the baseline, the benchmark and its rank among all variants.

Known limits of the walk-forward, also exported in the report: variants are continuous
simulations, so a test window inherits positions built earlier, and stitched returns ignore
the cost of switching variant between folds.

## Money and numbers

| Quantity | Representation |
| --- | --- |
| Prices, cash, NAV, costs, P&L | integer paise (INR 0.01) |
| Portfolio weights and caps | integer parts per million |
| Cost rates, multipliers, configured caps | `Decimal`, parsed from quoted strings |
| Factor values, z-scores, returns, risk statistics | 64-bit floats (dimensionless) |

Report JSON prints INR amounts as decimal strings. Floats never carry money.

## Errors

Every failure crossing a boundary is an `EngineError(code, message, details)`. The CLI maps
codes to exit codes and prints the error as JSON on stderr.

| Code | Exit | Meaning | Example |
| --- | --- | --- | --- |
| `INVALID_INPUT` | 10 | Data breaks a row-level rule or does not match its manifest hash | altered price, non-finite benchmark level |
| `SCHEMA_MISMATCH` | 11 | Table or manifest schema version or columns differ | input schema version 2.0.0 |
| `CONFIG_INVALID` | 12 | Configuration or environment value is not acceptable | unknown `TRADING_MODE`, bad quantile |
| `MISSING_CAPABILITY` | 13 | A mode or provider capability is not implemented | `TRADING_MODE=paper` |
| `STALE_INPUT` | 14 | A source ends before the calendar, or history covers no rebalance | prices end early |
| `PERMISSION_DENIED` | 15 | Rights to use the data are not established | manifest not marked synthetic |
| `SOURCE_UNAVAILABLE` | 16 | A file or directory is missing or unreadable | no fixture directory |
| `LOOKAHEAD_VIOLATION` | 17 | An observation used an input not yet available | decision time before the close |
| `INFEASIBLE_CONSTRAINTS` | 18 | Caps cannot be met while fully invested | ten names under an 8% cap |
| `RECONCILIATION_BREAK` | 19 | A ledger identity does not hold | cash does not reconcile |
| `DEADLINE_EXCEEDED` | 20 | The run passed `--deadline-seconds` | |

Other exit codes: 0 success, 1 unexpected error, 2 a check failed, 3 no status file,
4 last run did not succeed, 130 interrupted. The engine fails closed: a failed validation
stops the run, and no report is written from partially validated inputs.

## Observability

- **Logs:** JSON lines on stderr, each with `ts`, `level`, `run_id`, `event` and `fields`.
  Values under keys that look sensitive (token, secret, password, account, client ID and
  similar) are replaced with `[REDACTED]`. Fixture mode has nothing sensitive to log; the
  redaction is there so a later adapter cannot leak through this path.
- **Metrics:** counters (signals, rebalances, simulated and skipped trades, checks, failures
  by error code), gauges (sessions, price coverage) and stage timers, written to
  `run_metadata.json` with the environment and workload.
- **Job status:** `report` writes `status.json` (`running`, then `succeeded`, `failed` or
  `cancelled`, with the error). `status` prints it; `health` validates settings,
  configuration and inputs and prints source freshness and coverage.
- **Deadline and cancellation:** `--deadline-seconds` is checked at every simulated session;
  Ctrl-C is recorded as `cancelled`. Output files are written only after every simulation
  and check has finished, so a run stopped during computation leaves the previous outputs
  in place (with `status.json` showing the failure). `status.json` and `run_metadata.json`
  are replaced atomically; the report and tables are written file by file, so a run killed
  during the final write can leave a mixed set, which `status.json` will not show as
  `succeeded`.

## Module boundaries

```
domain/     contracts, schemas, ports, factor definitions, costs, money, time
adapters/   fixture I/O, fixture generator, fixture provider, cost schedule, unsupported provider
services/   market_data, universe, factors, ranking, portfolio, signals, simulation,
            analytics, walkforward | pipeline, evidence, reporting, failure_scenarios
```

Enforced by `tests/contract/test_project_contract.py`:

- `domain` imports neither `adapters` nor `services`.
- `adapters` do not import `services`.
- The core services (`market_data`, `universe`, `factors`, `ranking`, `portfolio`,
  `signals`, `simulation`, `analytics`, `walkforward`) import no adapter. They receive a
  `DataProvider` (the port in `domain/ports.py`) or plain frames.
- Nothing under `src` imports a network or subprocess module.

Not pure, and stated here so the diagram is not read as stricter than the code:
`services/pipeline.py` constructs the fixture provider and cost schedule, so it imports
adapters; `services/failure_scenarios.py` and `services/reporting.py` import fixture I/O
helpers to build broken datasets and to write files; `observability.py` imports the atomic
JSON writer from `adapters/fixture_io.py`. These are the composition and export layer.

### Adding a data source later

A new source implements `DataProvider`, declares its `Capability` set, and is selected in
`pipeline.build_context`. `require_capabilities` refuses a provider that lacks what a run
needs. Today every non-fixture mode is refused when settings are read, before any provider
is built. `adapters/unsupported.py` is a provider that declares no capabilities and refuses
every call; it is used by the contract tests to prove the capability check, and is not
reachable from the CLI. No broker, vendor or exchange adapter exists, and none should be
added without confirming the data rights and the provider's current terms first.

## Fixture dataset

`adapters/fixture_generator.py` builds the dataset from a seed: 80 instruments in eight
sectors, 1,511 sessions from 2018-12-17 to 2024-12-31 (weekdays less invented holidays,
which are not the real exchange calendar), daily prices on a 5-paise
tick, quarterly fundamentals with release times, and a cap-weighted benchmark. Returns have
a market factor, sector factors and small planted premia for the five factor groups.

It also plants the cases the tests depend on: a restatement released months after the
original (`SYN-EQ-0001`), a filing released half an hour after a month-end close
(`SYN-EQ-0002`), filings with no release time, a missing quarter, null and negative
balance-sheet values, an instrument with no fundamentals, late listings, a suspension, a
penny stock, an illiquid stock and a non-`EQ` series. The manifest lists each one.

`make verify-fixtures` regenerates the tables in memory from the seed and compares content
hashes. This has been done only on the environment recorded in the validation report.
