# Architecture

This document describes what is built. Assumptions and limits are in
[`assumptions.md`](assumptions.md); how to operate it is in [`runbook.md`](runbook.md).

## Pipeline

```text
bars and events → universe → signal → simulated orders → fills/costs → ledger → report
```

| Stage | Where | What happens |
| --- | --- | --- |
| Bars and events | `adapters/dataset_io.py`, `domain/dataset.py` | A dataset directory is read, checked column-wise in Polars and record-wise in the domain, and hashed |
| Universe | `domain/dataset.py` (`listed_on`) | The instruments listed on a session: on or after `listed_from`, before `delisted_on` |
| Signal | `strategy.py`, `strategies.py` | The strategy sees a point-in-time context and returns target weights or quantities |
| Simulated orders | `services/simulator.py` (`_decide`) | Targets minus holdings become market orders, eligible at a later session |
| Fills and costs | `services/simulator.py` (`_match`), `domain/execution.py`, `domain/costs.py` | Reference price, slippage, volume cap, cash check, charges |
| Ledger | `domain/ledger.py` | Double-checked cash, receivables, positions, marks, equity |
| Report | `domain/metrics.py`, `services/report.py`, `adapters/run_store.py` | Metrics, benchmark comparison, caveats, run directory |

## Layers

```text
cli.py ──▶ app.py ──▶ services/ ──▶ domain/
              │                        ▲
              └──────▶ adapters/ ──────┘
```

- `domain/` imports nothing else in the package. It holds the contracts and every rule
  with a right answer: money, time, calendar, point-in-time view, charges, fill
  arithmetic, ledger, metrics.
- `services/` imports only `domain/` (and the strategy interface). It never touches a file.
- `adapters/` imports only `domain/`. It reads and writes files and knows nothing about
  simulation.
- `app.py` is the only module that joins services to adapters. `cli.py` parses arguments,
  calls `app.py` and prints.

No adapter in this project holds credentials or talks to a network. If one is ever added,
it belongs in `adapters/`, behind the same domain contracts, and `services/` should not
change.

## Contracts

All records carry `schema_version` (currently `1.0.0`) and a stable id. A record with
another version is refused with `SCHEMA_VERSION_MISMATCH`. Definitions are in
`domain/contracts.py`.

| Contract | Key fields | Notes |
| --- | --- | --- |
| `Instrument` | `instrument_id`, `exchange`, `segment`, `symbol`, `tick_size_e4`, `lot_size`, `listed_from`, `delisted_on`, `isin`, `source` | Fixture stand-in for the instrument master service. `isin` may be unknown (`null`) |
| `Bar` | `instrument_id`, `session_date`, OHLC `_e4`, `volume`, `as_of`, `available_at`, `ingested_at`, `revision`, `source` | `bar_id` is `instrument:date:rN`. Several revisions of one bar may coexist |
| `CorporateAction` | `action_id`, `instrument_id`, `action_type`, `ex_date`, `available_at`, ratio, cash amount, pay date, terminal value, `source` | `SPLIT`, `BONUS`, `DIVIDEND`, `DELISTING`. A delisting's terminal value may be unknown |
| `Signal` | `signal_id`, `strategy_id`, `instrument_id`, `decided_at`, `decided_session`, `target_weight` or `target_qty` | Exactly one of weight or quantity |
| `SimOrder` | `order_id`, `signal_id`, `side`, `qty`, `fill_policy`, `decided_at`, `decided_session`, `eligible_session`, `expires_session`, `decision_price_e4` | Construction fails with `LOOKAHEAD_VIOLATION` if `eligible_session` is not after `decided_session`. Only `MARKET` is supported |
| `Fill` | `fill_id`, `order_id`, `qty`, `price_e4`, `reference_price_e4`, `charges`, `session_date`, `filled_at`, `bar_id` | `bar_id` names the bar that produced the price |
| `ChargeBreakdown` | brokerage, STT, exchange charge, SEBI fee, stamp duty, GST, `schedule_id` | Fixture stand-in for the tax and cost engine |
| `BacktestRun` | `run_id`, `seed`, `manifest` | The manifest is everything needed to repeat the run |

### Money, quantities and time

- Money is an integer number of 1/10,000 rupee. Fields ending in `_e4` are in those units.
  Floats are refused at every boundary (`to_e4(1e7)` raises), so a configuration must say
  `"20000000"`, not `2e7`.
- Rates are exact fractions parsed from decimal strings. Each charge component is rounded
  on its own, to the quantum and with the mode named in the fee schedule.
- Quantities are whole shares.
- Ratios reported as metrics (returns, Sharpe) are floats rounded to ten decimal places.
  They are computed from integer equity values, so they are the same on every machine.
- Stored timestamps are UTC with an explicit offset; a naive timestamp is refused.
  Session rules (09:15 to 15:30) are evaluated in Asia/Kolkata, a fixed UTC+05:30.
- Unknown is not zero. A missing ISIN, an unknown terminal value, a metric that cannot be
  computed (Sharpe with zero variance) and a benchmark that is absent are `null`, and the
  report says why.

### Error codes

`BacktestError` is the only exception raised on purpose. Callers branch on its `code`.

| Code | Meaning |
| --- | --- |
| `INVALID_INPUT` | A record breaks its contract: bad values, duplicates, a bar on a holiday, a dataset edited after it was hashed |
| `SCHEMA_VERSION_MISMATCH` | A file or record declares a version this build does not read |
| `CONFIG_INVALID` | The configuration is malformed, has an unknown key or names an unknown mode |
| `MISSING_CAPABILITY` | Well formed but not implemented: a limit order, a merger, SQL over a CSV-only dataset |
| `STALE_INPUT` | An effective-dated input does not cover the dates asked for: calendar, fee schedule, data |
| `PERMISSION_DENIED` | A mode that would need consent and entitlement was requested. Always refused |
| `SOURCE_UNAVAILABLE` | A dataset, file or run directory could not be read |
| `LOOKAHEAD_VIOLATION` | The engine was about to use information from the simulated future |
| `RECONCILIATION_FAILED` | Cash, positions or orders do not add up to the fills and the ledger |
| `VERIFICATION_FAILED` | A re-run from a manifest did not reproduce the stored result |

## Calendar

`TradingCalendar` (`domain/calendar.py`) has an id, a version, a source, a validity range,
session times, holidays and special sessions. Sessions are weekdays that are not
holidays, plus special sessions. Asking about a date outside the validity range raises
`STALE_INPUT`: the calendar does not guess. The calendar id and version are recorded in
every run manifest, so a result names the calendar it was computed with.

A bar dated on a non-session is `INVALID_INPUT` at load time.

## Point-in-time data

Each bar has two clocks:

- `as_of`: the instant the bar describes, the session close;
- `available_at`: the instant it could first have been known.

A correction is a new row for the same instrument and session with a higher `revision`
and a later `available_at`. Earlier revisions are kept.

`PointInTimeView` (`domain/pit.py`) holds the bars sorted by `available_at` and releases
them as the simulated clock advances. The clock cannot go backwards, and releasing a bar
whose `as_of` is later than the clock raises `LOOKAHEAD_VIOLATION`. A strategy has no
other route to prices: `DecisionContext` wraps the view and exposes no dataset.

`PitStore` (`adapters/pit_store.py`) answers the same question with DuckDB over the
Parquet file: for each instrument and session, the highest revision with
`available_at <= as_of`. `tests/integration/test_pit_and_adapters.py` checks that the SQL
and the in-memory view return identical rows at eight instants, including the exact
microsecond a bar and a correction are published.

Two readers, two rules:

| Reader | Sees |
| --- | --- |
| The strategy | What was published by the decision time, restated for splits and bonuses that have both taken effect and been published |
| The matching step | The latest revision of the bar for the fill session ("venue truth"): a trade happens at the real price, even if the vendor's first print was wrong |

## The session loop

`Simulator.run` (`services/simulator.py`) makes one pass over the sessions in the window.
There is no event queue: with daily bars, a fixed order of steps per session is simpler to
reason about and gives the same guarantees.

| Step | Simulated time | Actions |
| --- | --- | --- |
| Pre-open | open − 15 min | Pay dividends that are due. Apply splits, bonuses, dividends and delistings with today's ex-date. Cancel working orders in an instrument that splits or is delisted |
| Match | open or close, by fill policy | For orders decided on an earlier session: sells first, then buys; apply the volume budget, slippage, tick rounding, cash limit and charges; book the fill |
| Close | close | Cancel expired orders. Mark positions at the close. Record the equity snapshot |
| Decision | close + `decision_delay_minutes` (default 15) | Release bars published by now. Ask the strategy for targets. Turn differences into orders eligible `execution_lag_sessions` later |

Bars are published ten minutes after the close in the fixtures, so a decision fifteen
minutes after the close sees the day's bar, and one made five minutes after does not. A
bar published late is simply not there yet, and a signal for an instrument whose newest
visible bar is older than `max_data_age_sessions` is rejected as `STALE_DATA`.

### Lookahead guards

There are four, so that one mistake does not open the door:

1. `ExecutionSettings` refuses `execution_lag_sessions < 1` (`LOOKAHEAD_VIOLATION`).
2. `SimOrder` cannot be constructed with `eligible_session <= decided_session`.
3. `_match` refuses to fill from a bar that is not strictly later than the order's
   decision, in both session date and timestamp.
4. `PointInTimeView` refuses to release a bar from the future or to move its clock back.

### Orders and fills

- A strategy states the portfolio it wants, not a delta. When it returns targets, every
  order still working towards the previous targets is cancelled (`SUPERSEDED`), and new
  orders are created for the difference between the targets and current holdings.
  Returning `None` leaves working orders alone.
- Weight targets are sized on equity valued at the prices the strategy can see, rounded
  down to the lot size.
- Reference price: next eligible open (`next_open`), close (`next_close`) or the bar's
  OHLC average (`next_ohlc4`).
- Slippage moves the price against the order by `slippage_bps`, plus a per-fill draw of
  up to `slippage_jitter_bps` from the run's seeded generator, then rounds to the tick
  against the order (buys up, sells down).
- With `max_participation_rate` set, all orders in one instrument share that fraction of
  the session's volume. What does not fit waits for the next session until
  `order_ttl_sessions` runs out, then is cancelled (`EXPIRED`).
- A buy is cut to what cash can cover including its charges, and the rest is cancelled
  (`INSUFFICIENT_CASH`). There is no leverage and no short selling.
- No bar or zero volume on a session means no fill that session. It is counted in the
  diagnostics and reported as a caveat.

Every rejected signal and cancelled order has a reason code in the `rejections` and
`orders` tables.

### Corporate actions

| Action | Holdings | Strategy's price history |
| --- | --- | --- |
| Split, bonus | Share count scaled before the open of the ex-date; cost basis unchanged; a fractional share is paid in cash at the restated previous close | Earlier prices are restated once the action has both taken effect and been published |
| Dividend | Accrued as a receivable on the ex-date for shares held before the open; paid to cash on the pay date | Not restated: it is a price history, not a total-return history |
| Delisting | Paid at the terminal value if recorded. If not: carried at the last mark and reported as unresolved (`freeze`), or written off (`write_off`) | The instrument leaves the tradable universe; its history remains |

Holdings always follow the ex-date, because that is when the exchange changes them,
whoever has heard about it. What the strategy may *know* follows publication. An action
published after it took effect is counted (`actions_published_after_effect`) and
reported as a caveat.

A delisted holding is never removed without a ledger entry. Equity excluding unresolved
holdings is reported next to equity, because a frozen value is an assumption.

## Charges

`FeeSchedule` (`domain/costs.py`) is effective-dated and keyed by exchange, segment and
product. It lists the rate, the paying side and an optional cap for each component, the
GST rate and base, and the rounding rule. `FeeScheduleBook.select` picks the schedule in
force on the fill date; overlapping schedules are refused at load, and no schedule for a
date is `STALE_INPUT`, not zero. The schedule ids used by a run are in its manifest, with
their `verified` flag.

## Ledger and reconciliation

`Portfolio` (`domain/ledger.py`) posts one entry per change: deposit, buy, sell, charges,
split, cash in lieu, dividend accrual, dividend payment, delisting proceeds, write-off or
freeze. At the end of every run, `reconcile` recomputes cash, receivables and share
counts from the entries and from the fills, checks the identity

```text
net P&L = realised + unrealised + dividends − charges
```

and raises `RECONCILIATION_FAILED` if anything disagrees. A run that does not reconcile
produces no result.

## Evaluation

`domain/metrics.py` computes metrics from the integer equity curve: total return, CAGR,
annualised volatility, Sharpe, Sortino, maximum drawdown with its dates, turnover, and
P&L by source. The benchmark comparison uses sessions where both series have a value and
reports excess return, tracking error, information ratio, beta and correlation. The
fixture benchmark is a price index, which the report states.

### Walk-forward

`services/walkforward.py` cuts the window into consecutive folds. In each fold every
parameter combination is backtested on the training sessions, the best by the objective
(`sharpe` or `total_return`; ties go to the first in grid order) is run once on the test
sessions, and the test runs are chained into an out-of-sample curve.

Isolation is by construction. A training run is handed `dataset.truncate_sessions(train_end)`:
a dataset with no later bar, no later corporate action, no later benchmark level, no
correction published after the cut-off and no knowledge of a later delisting. The report
counts every backtest that was run and states that no correction for multiple testing is
applied.

## Reproducibility

| Hash | Covers |
| --- | --- |
| `content_hash` | The dataset: calendar, instruments, every bar revision, corporate actions, fee schedules, benchmark. Recomputed on load; a mismatch with the manifest is `INVALID_INPUT` |
| `config_hash` | The canonical configuration (every value has one spelling), the strategy's name, parameters and source hash, the cost model, the engine version and the fill model version |
| `run_id` | First 16 hex digits of sha256 over the config hash, the content hash and the seed |
| `result_hash` | All eight output tables: signals, orders, fills, ledger, equity, rejections, corporate actions, delistings |

Randomness comes only from `derive_rng(seed, stream)`, one independent generator per
named stream, so adding a draw in one place does not shift another. Nothing reads the
clock, the environment or hash ordering on the way to a result. Wall-clock timings,
paths, the correlation id and the environment are written to `runtime.json`, which is
not hashed.

`verify` rebuilds the run from `manifest.json` and compares nine things: the dataset
hash, strategy source hash, engine version, fill model version, config hash, run id,
result hash, the hash of the stored tables and the hash of the stored metrics.

## Run directory

```text
runs/<run_id>/
  manifest.json     identity: config, hashes, dataset, strategy, seed, versions, mode
  metrics.json      metrics, benchmark comparison, diagnostics, reconciliation
  report.json       the above plus assumptions and caveats, machine-readable
  report.md         the same, for reading
  runtime.json      timings, counters, correlation id, environment (not hashed)
  tables/*.parquet  signals, orders, fills, ledger, equity, rejections,
                    corporate_actions, delistings (fixed schemas)
runs/status/<job>.json   last job status: state, summary or error, correlation id
```

Writing a run again with the same inputs produces byte-identical tables. Each file is
written under a temporary name and renamed into place, and the manifest is written last,
so a directory without `manifest.json` is an interrupted write and is not read as a run.

## Observability

- **Logs**: JSON lines on stderr with `ts`, `level`, `event`, `correlation_id` and fields.
  Values under keys that look like credentials or personal identifiers are replaced with
  `[REDACTED]` at any depth. An unexpected exception is logged by type only, never by
  message. Level comes from `--log-level` or `EBP_LOG_LEVEL`.
- **Counters**: events by name, written to `runtime.json`.
- **Diagnostics**: per run, in `metrics.json`: bars released, revisions seen, data
  coverage and gaps, sessions where orders met no bar or no volume, orders limited by
  volume or cash, stale marks, late corporate actions, decisions taken.
- **Job status**: `runs/status/run.json`, `walk-forward.json` and `reports/status.json`
  record `SUCCEEDED` or `FAILED`, with the error code on failure. Files are written
  atomically.
- **Caveats**: `services/report.py` derives them from the run itself, so a report cannot
  omit that its data was synthetic, its fee rates unverified or its fills volume-limited.

Everything runs as a local batch job on files. There are no queues, network calls,
retries or credentials, so there is nothing to bound, time out or fail closed on beyond
the mode check, which refuses every mode except `fixture` before a command starts.

## Adapters for existing projects

`adapters/tdi_corporate_actions.py` reads corporate action events in the record format
of `Trading-Data-Infrastructure/financial-corporate-actions-engine`. It resolves that
engine's versioned history (corrections and cancellations) as of a chosen instant and
maps splits, reverse splits and INR cash dividends onto `CorporateAction`. Everything
else is returned as quarantined or ignored, with a code, and `strict=True` raises
instead. It does not import that project. The reasons are in
[`assumptions.md`](assumptions.md#reuse-of-existing-projects).
