# Indian Factor Investing Engine

A reproducible research pipeline for Indian equity factors (value, momentum, quality, size,
volatility): point-in-time inputs, audited factor formulas, sector-aware ranking, long-only
constrained portfolios, a rebalance simulation with costs, and walk-forward analysis.

**Status: fixture-mode MVP.** It runs offline on a synthetic dataset that ships with the
repository. It places no orders, connects to no broker or data vendor, and needs no
credentials. The dataset has factor premia planted by its generator, so every performance
figure below describes the generator, not a market. Nothing here is investment advice or
evidence of profitability.

## Quickstart

Needs Python 3.9 or newer and `make`. Network access is needed once, for `make setup`.

```bash
make setup      # create .venv and install the pinned dependencies
make demo       # milestone walk-through, scenario checks, failure scenarios
make report     # write reports/latest/ (JSON, Markdown, Parquet tables, run metadata)
make ci         # lint, types, all tests, fixture check, secret scan, demo, report
```

Other targets: `make test`, `make integration-test`, `make lint`, `make health`,
`make status`, `make verify-fixtures`, `make examples`, `make secret-scan`,
`make audit-runtime` and `make audit` (both need network), `make clean`, `make reset`.
`make help` lists them.

The CLI behind the targets is `PYTHONPATH=src .venv/bin/python -m factor_engine <command>`
with commands `demo`, `report`, `health`, `status`, `generate-fixtures` and `assumptions`.

## Pipeline

```mermaid
flowchart LR
    F[(Fixture tables<br/>Parquet + manifest)] --> P[DataProvider<br/>DuckDB point-in-time query]
    P --> U[Universe<br/>eligibility rules]
    P --> O[Factor observations<br/>value, available_at]
    U --> R[Ranking<br/>winsorise, sector z-score, composite]
    O --> R
    R --> W[Portfolio weights<br/>caps, retention, turnover control]
    W --> S[Rebalance simulation<br/>integer shares, costs]
    S --> A[Attribution and analytics<br/>benchmark, exposure, drawdown]
    A --> X[Walk-forward and sensitivity]
    X --> Rep[report.json / report.md / tables]
```

Each arrow is a versioned contract (`FactorObservation`, `UniverseSnapshot`,
`PortfolioWeights`, `Rebalance`, `Attribution`) that is validated where it is produced.
[docs/architecture.md](docs/architecture.md) describes the contracts and rules.

## What is implemented

| Milestone | What it does | Baseline it is compared with in the demo |
| --- | --- | --- |
| M1 | Seven documented descriptors in five groups, publication lags, restatement handling, five eligibility rules with reason codes | Final reported figures used regardless of release time (look-ahead biased) |
| M2 | Winsorisation, sector z-scores with a universe fallback, documented missing-value policy, composite rank | M1 observations ranked with no winsorisation and universe-wide z-scores |
| M3 | Long-only top-N portfolios with name and sector caps, a retention buffer and a one-way turnover cap, weights in exact parts per million | Uncapped rank-weighted top-N with no buffer and no turnover cap |
| M4 | Monthly rebalance simulation in integer shares and paise with itemised costs; synthetic benchmark and equal-weight universe comparison | The same portfolios with every cost rate set to zero |
| M5 | Factor exposure, drawdown and sensitivity over walk-forward windows, with variant selection on training data only | The baseline configuration in each test window |

Also implemented: the five scenario checks required by the plan, five failure scenarios that
must be refused, error codes mapped to process exit codes, structured JSON logs with a run
ID, stage timers and counters, a job status file, a deadline option, and a deterministic
fixture generator.

## Results on the committed fixture

From `make report` on dataset `syn-in-eq-3deb5199f0ad` (80 synthetic instruments, 1,511
sessions, seed 20261128), simulated from 2020-01-01 to 2024-12-31 with 60 monthly rebalances
and INR 10 crore of starting capital:

| | Total return | Annualised | Volatility | Max drawdown |
| --- | --- | --- | --- | --- |
| Strategy, net of costs | 95.69% | 14.51% | 16.92% | -28.54% |
| Strategy, zero costs | 103.89% | 15.46% | 16.92% | -28.50% |
| Synthetic benchmark `SYNCAP_TR` | 83.37% | 13.01% | 18.57% | -32.89% |
| Equal-weight universe, zero costs | 80.10% | 12.60% | 17.45% | -31.46% |

- Final NAV INR 195,689,368.03. Costs were INR 6,083,936.32 on 1,285 simulated trades
  (24.7 bps of traded value); mean one-way turnover was 13.24% per rebalance.
- Out of sample the baseline configuration trailed the benchmark in two of the three
  walk-forward test years (2022: 2.26% against 4.67%; 2023: 17.47% against 33.28%;
  2024: 10.64% against 2.95%). Stitched over the three years it returned 32.90% against
  43.62% for the benchmark.
- Eight of the nine sensitivity variants returned more than the baseline over the full
  period (equal weighting 113.08%, universe-wide z-scores 110.90%); only doubled costs
  returned less. The baseline's caps were chosen so that each one binds on this fixture,
  not to maximise return, and it was left as it is.

[examples/](examples/README.md) holds the full sample report and a worked example that
rebuilds three of its figures from the raw fixture rows.

## Scope limits

- **Fixture mode only.** `TRADING_MODE` defaults to `fixture`. `paper`, `sandbox` and
  `live_read_only` are refused with `MISSING_CAPABILITY`; any other value is a configuration
  error. There is no order placement, funds transfer, broker login or account access
  anywhere in the code, and a test fails if such code appears.
- **Synthetic data only.** The provider refuses a dataset whose manifest does not declare
  itself synthetic. Instrument IDs (`SYN-EQ-0001`…), ISIN-shaped codes and the benchmark are
  invented. No licensed, scraped or redistributed data is included.
- **Not verified against any exchange, broker or regulator.** Cost rates, the trading
  calendar, tick and lot sizes and filing-lag conventions are stated assumptions; see
  [docs/assumptions.md](docs/assumptions.md), where each is labelled `unverified_external`
  or `not_performed` where that applies.
- **Simplified market model.** Fills at the next session's close with a flat slippage rate,
  no market impact, no partial fills, no corporate actions, no taxes on gains, no
  survivorship or index-membership history.

## Implemented and planned

| Area | State |
| --- | --- |
| Fixture provider, point-in-time fundamentals, factors, ranking, portfolios, simulation, attribution, walk-forward, sensitivity, reports | Implemented and tested |
| Offline lint, type check, unit / contract / scenario / integration tests, secret scan | Implemented; run locally |
| GitHub Actions workflow | Written, never executed on GitHub |
| Dependency vulnerability audit | `make audit-runtime` (what the engine imports) reports nothing known. `make audit` (everything pinned) **fails**: 13 advisories in 5 development-tool packages, none with a fixed release for Python 3.9. See the validation report. |
| Paper, sandbox or read-only data adapters | Not implemented; the `DataProvider` port and capability check are the extension point |
| Factor covariance and attribution with uncertainty (the plan's stretch goal) | Not started |

## Documentation

- [docs/architecture.md](docs/architecture.md): contracts, rules, module boundaries
- [docs/runbook.md](docs/runbook.md): setup, configuration, reset, failure diagnosis, deletion, recovery
- [docs/assumptions.md](docs/assumptions.md): every assumption with its verification status (generated)
- [docs/validation-report.md](docs/validation-report.md): what was run, what was observed, what was not verified
- [plan.md](plan.md): the project plan and its checklist

## Layout

```
config/baseline.toml      versioned research configuration
fixtures/synthetic_v1/    synthetic dataset, manifest with content hashes, cost schedule
src/factor_engine/
  domain/                 contracts, ports, factor definitions, money, time, costs
  adapters/               fixture provider (DuckDB), generator, cost schedule loader
  services/               universe, factors, ranking, portfolio, simulation, analytics,
                          walk-forward, pipeline wiring, reporting, failure scenarios
tests/                    unit, contract, scenarios, integration
examples/                 sample report and worked example
scripts/secret_scan.py    offline secret scan
docs/                     architecture, runbook, assumptions, validation report
```
