# Assumptions, verification and limits

Recorded on 28 November 2026 for engine version 0.1.0. This document separates what was
checked from what was assumed. Where something was not verified, it says so.

## What was verified, and how

All of the following were run on one machine: macOS 26.5 on arm64, CPython 3.9.6,
polars 1.36.1, duckdb 1.4.5.

| Claim | Evidence | Command |
| --- | --- | --- |
| The six required scenarios hold | 87 scenario tests, each scenario in its own module | `make test` |
| The scenario tests can fail | 12 deliberate defects, one per behaviour, each caught by a test; an unmodified control passes | `make mutation-check` |
| The arithmetic is right on a known case | A seven-session run worked out by hand to the paisa ([`fixtures/README.md`](../fixtures/README.md)) matches fill by fill and session by session | `make integration-test` |
| The same inputs give the same result | Result hashes equal across repeated runs, across processes with different `PYTHONHASHSEED`, and after a write/read round trip; `verify` passes nine checks | `make demo` |
| Tampering is detected | Edited dataset, edited table and edited metrics are each caught | `make failure-demo`, `make integration-test` |
| An interrupted write is not read as a run | A failure part-way leaves no manifest; `verify` refuses it; a re-run completes it | `make integration-test` |
| SQL and in-memory point-in-time views agree | Identical rows at eight instants, including the microsecond of publication | `make integration-test` |
| The ledger reconciles | Re-derived from entries and from fills at the end of every run; a mismatch aborts the run | every run |
| Lint, format, dependency consistency, secret scan | Clean | `make lint` |
| Known advisories in pinned packages | One, in a development dependency; see [Dependencies](#dependencies) | `make audit` |

The whole suite is 309 tests: unit 97, contract 54, scenarios 87, integration 71.

### Performance

Single wall-clock measurements from `make bench`: a two-year window (514 sessions),
`momentum_rotation`, 5 bps slippage with jitter, 5% participation cap. Two runs on this
machine gave:

| Instruments | Bar rows | Backtest (s) | Load and validate (s) |
| --- | --- | --- | --- |
| 8 | 3,775 | 0.09 to 0.18 | 0.07 to 0.25 |
| 50 | 25,363 | 0.27 to 0.78 | 0.42 to 0.95 |
| 200 | 102,463 | 0.84 to 1.55 | 1.53 to 2.84 |

The spread between the two runs is machine load, not the code. These figures show that
the fixture sizes are comfortable. They are not a performance claim, and no service-level
target is derived from them. A reasonable regression alarm for this machine would be the
200-instrument backtest taking more than about 5 seconds.

## What was not verified

- **Nothing was checked against a broker, an exchange or a data vendor.** No API was
  called and no account, order, position, quote or contract note was used. Any statement
  here about how Indian markets work is a modelling assumption for the fixtures.
- **Fee rates.** The schedules in the fixtures are illustrative round numbers, marked
  `verified: false`. STT, exchange transaction charges, the SEBI fee, stamp duty and GST
  rates, the sides they apply to, their caps and their rounding were **not** checked
  against current exchange circulars, SEBI notices, state stamp rules or any broker's
  tariff. Brokerage is zero in the fixtures, which is not a statement about any broker.
- **Holiday list.** The fixture calendar is hand-written. It is not NSE's or BSE's list
  and omits most market holidays, special sessions and Muhurat trading.
- **Market data.** No real or licensed data was used. Generated prices are a seeded
  random walk with invented corporate actions; they have no statistical resemblance to
  any security, and results on them say nothing about any strategy.
- **Other environments.** Only CPython 3.9.6 on macOS arm64 was run. Linux, Windows and
  later Python versions are expected to work and to give the same hashes, because no
  result depends on floating-point accumulation order, locale, timezone database or hash
  ordering, but this was not tested.
- **The sibling projects.** The adapter for Trading-Data-Infrastructure corporate action
  events was tested against records written here in that project's documented format,
  not against that project's own output.

## Modelling assumptions

Each has an id that appears in every report (`report.json`, `assumptions`).

| Id | Assumption | Consequence |
| --- | --- | --- |
| A-CLOCK | The strategy decides after the close, using bars published by then. Orders are first eligible a later session | A strategy that needs intraday reaction cannot be expressed |
| A-FILL | One reference price per order per session, from the daily bar: open, close or OHLC average | No intraday path, queue position, price band, auction or partial-day halt. `next_ohlc4` is a rough proxy for a day's average price, not VWAP |
| A-VOLUME | The participation cap limits quantity only; the price does not depend on size | Market impact is not modelled. Large orders look cheaper than they would be |
| A-CASH | Long only, no leverage. Sale proceeds are usable in the same session | T+1 settlement, margin, early pay-in and auction penalties are not modelled |
| A-COSTS | Brokerage, STT, exchange charge, SEBI fee, stamp duty, GST, from effective-dated schedules | No depository charges, no tax on gains, no account-level fees |
| A-CORPORATE-ACTIONS | Splits and bonuses change share counts before the open of the ex-date; dividends accrue on the ex-date and are paid gross on the pay date | No TDS on dividends. No record-date mechanics: holding before the open of the ex-date is what counts |
| A-DELISTING | Paid at the recorded terminal value; otherwise frozen at the last mark and flagged, or written off | A frozen value is an assumption, so equity excluding it is reported alongside |
| A-MARKS | Positions are valued at the session close; with no bar, at the last close, counted as stale | A suspended holding shows no volatility while suspended |
| A-MONEY | Integers in units of 0.0001 rupee; ratios as floats rounded to ten places | Exact and portable |

Further choices worth knowing:

- **Venue truth for fills.** A fill uses the latest revision of the bar for the fill
  session, even if the correction was published later, on the reasoning that the trade
  happened at the real price. The strategy only ever sees what was published.
- **Walk-forward and corrections.** A fold's dataset is cut off at the end of its last
  session, including corrections published after that. If a bar inside a fold is
  corrected after the fold ends, the fold's fills use the uncorrected bar, whereas a
  single run over the whole period would use the corrected one. This keeps folds
  isolated at the cost of a small inconsistency on such bars.
- **Fold boundaries.** Each test window starts from the initial cash with no positions,
  and positions open at the end of a window are marked, not sold. Chained out-of-sample
  figures therefore understate trading costs at boundaries. The walk-forward report says
  so.
- **No multiple-testing correction.** The walk-forward report counts every backtest it
  ran and applies no deflation to the chosen objective.
- **Fractional entitlements.** A fraction of a share created by a split or bonus is paid
  in cash at the previous close restated for the action. Real treatment varies by
  company and registrar.
- **Sizing.** Weight targets are sized on equity valued at prices the strategy can see,
  and filled at a later price, so realised weights differ from targets. Buys that cash
  cannot cover are cut down.
- **Benchmark.** The fixture benchmark is an equal-weighted price index of the generated
  universe. It excludes dividends and costs; the report states this next to any
  comparison.
- **Unknown mode names.** `paper`, `sandbox` and `live_read_only` are refused with
  `PERMISSION_DENIED` because they name modes that would need consent and entitlement.
  Any other value, including `live`, is `CONFIG_INVALID`: there is no such mode to deny.

## Before any use with real data

None of this was done. Each item needs a current primary source, with the date checked
and the URL recorded here.

| Item | What to verify |
| --- | --- |
| Charges | Current STT, exchange transaction charge, SEBI turnover fee, stamp duty and GST rates; which side pays; caps; rounding on the contract note; the broker's own tariff |
| Calendar | The exchange's published trading holidays, special sessions and timings for each year in the window |
| Data rights | That the data may be stored, used for research and, if relevant, redistributed |
| Corporate actions | Source, completeness and ex-date conventions; treatment of fractions; TDS on dividends |
| Delistings | Exit prices and dates; suspensions that are not delistings |
| Instruments | Tick sizes, lot sizes, series, symbol changes and ISIN changes over time |
| Settlement | The settlement cycle and its effect on usable cash |
| Publication times | When the vendor's end-of-day bar and its corrections actually become available |

## Reuse of existing projects

The plan asks that two existing projects be inspected for interfaces, tests and licensing
before reuse, preferring an adapter to duplicated code. Both were read from their public
GitHub source archives on 28 November 2026.

### `Trading-Software/projects/06-event-driven-backtesting-engine`

| Finding | Detail |
| --- | --- |
| Licence | Its README states: "No license has been chosen." There is no licence to reuse its code under |
| Python | `requires-python = ">=3.12"`; only Python 3.9 was available here |
| Fit | Its fee model has no notion of which side pays a charge, and it has no hooks for delistings or an exchange holiday calendar, all of which this project needs |

**Decision: not reused, and no code copied.** The simulator here was written
independently. Its general conventions (deterministic seeded runs, explicit fill models,
a ledger checked against fills) are common practice and were followed as such. If that
project gains a licence and the missing hooks, an adapter that runs it as an alternative
engine behind `run_backtest`'s inputs and outputs would be the way to connect them.

### `Trading-Data-Infrastructure/financial-corporate-actions-engine`

| Finding | Detail |
| --- | --- |
| Licence | Its `pyproject.toml` declares MIT. There is no `LICENSE` file in the project's own directory; the rest of that repository was not examined |
| Python | `requires-python = ">=3.9"` |
| Interface | A versioned `CorporateActionEvent` record (schema 1.0.0) with correction and cancellation revisions, documented in its `docs/contracts.md` |

**Decision: an adapter that reads its record format, without importing it.**
`adapters/tdi_corporate_actions.py` maps that record onto this project's
`CorporateAction`. Reading the format rather than importing the package keeps this
project runnable on its own and makes no use of that project's code. Conventions taken from its documentation: a split ratio is new shares per old
shares; `dividend_basis` is `post_split` by default. Records with `pre_split` basis,
non-INR dividends, non-integer ratios, mergers and spin-offs are quarantined rather than
approximated.

The adapter has been tested only against sample records written for this project.

### Prerequisite projects

The instrument master service, the tax and cost engine and the tick replay engine exist
only as plans. `Instrument`, `FeeSchedule` and `ChargeBreakdown` here are local,
versioned fixture contracts standing in for the first two. When those projects exist,
they should be connected through adapters that produce these contracts, and these
definitions should give way to the shared ones. Tick replay is not used.

No asset, infrastructure or code belonging to SAAT was used or assumed.

## Departures from the proposed design

The plan's stack and contracts are recommendations. Where this implementation differs:

| Plan | Built | Why |
| --- | --- | --- |
| "Event-driven simulator" | A fixed sequence of four steps per session | With daily bars there is one event time per step. A queue would add ordering questions without adding fidelity. The steps are where an event loop would dispatch if intraday data were added |
| Polars, Parquet, DuckDB | Polars for columnar validation and I/O; Parquet for bars and run tables; DuckDB for point-in-time SQL. The simulator's inner loop is plain Python over integers | Exact integer arithmetic and determinism matter more than speed at this size |
| `src/domain`, `src/adapters`, `src/services` | `src/equity_backtest/{domain,adapters,services}` | An importable package name |
| `BacktestRun(manifest, seed)` | `BacktestRun` plus a run directory whose `manifest.json` is that manifest | The manifest is what makes a run repeatable |

## Dependencies

- `requirements.lock` pins exact versions, written from `pip freeze` in a clean
  environment. It does not pin hashes, so it relies on the package index serving the same
  files for the same versions; hash-pinning across platforms (for example with
  `pip-compile --generate-hashes`) has not been set up. `make deps-check` fails if the
  environment differs from the lock.
- Runtime dependencies are `polars` and `duckdb` only.
- **Known advisory, accepted with a mitigation.** `pip-audit` reports `PYSEC-2026-1845`
  (CVE-2025-71176) against `pytest` 8.4.2: on UNIX, pytest uses a predictable
  `/tmp/pytest-of-<user>` directory, which another local user could exploit. The fix is
  in pytest 9.0.3, which requires Python 3.10; it cannot be installed on the Python 3.9
  used here. pytest is a development dependency and is not imported at run time.
  Mitigation: `pyproject.toml` sets `--basetemp=.pytest_tmp`, so tests use a directory
  inside the project instead of the shared one. `make audit` ignores this one id by name
  (`AUDIT_IGNORE` in the `Makefile`). **When Python 3.10 or later is the baseline, move
  the lock to pytest 9.0.3 or later and remove the exception.**

## Environment notes from the build

- Only Python 3.9.6 was available, so the code avoids later syntax and library features.
- The project was built in a sandbox that does not allow writing to a directory named
  `.venv`. Development and every verification run therefore used other environment
  directories (`make VENV=…`). The `setup` recipe was run that way, in a clean copy of
  the tree, and reproduced the demo's hashes; it was not run with the default `.venv`
  name.
- The clean-copy reproduction was a file copy of the tree, not a git checkout: the
  directory was not under version control.

## Open questions

- Which broker's tariff, if any, the default fee schedule should represent.
- Whether fills should use first-print or corrected bars when the two differ
  (currently corrected).
- Whether sale proceeds should be held back for a settlement cycle.
- How the instrument master will represent symbol and ISIN changes, which this project
  sidesteps by using a stable `instrument_id`.
