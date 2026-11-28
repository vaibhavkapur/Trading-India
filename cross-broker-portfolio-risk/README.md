# Cross-Broker Portfolio Risk Engine

Consolidates read-only position snapshots from several Indian brokerage accounts into one
book and reports exposure, concentration, deterministic stress results, limit status and
optional historical risk, with explicit warnings when an account is missing or a price is
stale.

**Status: MVP vertical slice, fixture mode only.** Everything runs offline on synthetic
data. There is no broker connectivity, no order placement and no persistence. See
[What is and is not implemented](#what-is-and-is-not-implemented).

This is engineering software, not investment advice. Outputs depend on the assumptions in
[docs/assumptions.md](docs/assumptions.md).

## Quickstart

Requires Python 3.9 and GNU Make. It has been validated on Python 3.9.6 (macOS arm64)
only; the lock file is specific to that interpreter. Setup needs network access once
(PyPI and one pinned GitHub dependency); everything after that is offline. No
credentials are needed.

```sh
make setup             # create .venv and install pinned dependencies
make test              # unit and contract tests
make integration-test  # integration and scenario tests
make demo              # baseline walkthrough, then the degraded (failure) scenario
make report            # risk reports, assumptions and validation report into reports/
make serve             # optional: read-only API on http://127.0.0.1:8029
```

`make lint` runs ruff, mypy, bandit and the secret scan. `make help` lists every target.

## What it computes

For the shipped `baseline` scenario (three accounts, twelve positions):

| Measure | Value (INR) | Meaning |
|---|---:|---|
| Gross notional | 1,16,15,150.00 | Sum of absolute line notionals. Never reduced by netting. |
| Gross after contract netting | 67,95,150.00 | Lines net only within the same contract or the same ISIN. |
| Net notional | 31,88,750.00 | Signed sum of line notionals. |
| Net delta exposure | 9,64,964.00 | Signed sensitivity to underlying moves, options at model delta. |

These are separate numbers on purpose. A long December index future at one broker and a
short one at another cancel in the netted figure but both remain in gross. A January
future, a stock future against the cash stock, or a call against a put do not net at all;
their offsetting effect appears only in delta exposure by underlying.

The report also carries, per position, quantity, multiplier, price, price age and status;
sector concentration; three deterministic stress scenarios with options fully revalued;
limit checks; one-day historical VaR and expected shortfall when enough history exists;
and the provenance (source, effective time, ingestion time, sha256) of every input.

[examples/README.md](examples/README.md) derives the baseline numbers by hand from the
fixtures.

## How it behaves when data is bad

| Situation | Behaviour |
|---|---|
| A broker source is unavailable, denied, corrupt or the wrong schema version | Account marked `MISSING`; report `PARTIAL`; totals cover only accounts that reported |
| A snapshot covers only holdings or only positions | Account `PARTIAL`; report `PARTIAL` |
| Price older than 120 s | Used, flagged `STALE` on the position, counted in `freshness`, warned |
| No price | Position excluded from every total and listed as unvalued; never treated as zero |
| Lot size disagrees with the instrument master, or units are not whole lots | Line rejected with a reason; never guessed |
| Limit not breached but data incomplete | `INDETERMINATE`, never `OK` |
| Shared reference data missing or invalid | Run fails with an error code; no report |
| Mode other than `fixture` | Refuses to start (`CAPABILITY_MISSING`); no fallback |

Unknown values are `null` in the report. Money is exact decimal, serialised as strings.

## Architecture

```mermaid
flowchart LR
  subgraph adapters
    F[Fixture provider<br/>versioned JSON + CSV]
    O[Option model adapter<br/>pinned Trading-Risk pricer]
  end
  subgraph domain
    C[M1 consolidate<br/>identity, kinds, coverage]
    V[M2 value<br/>price, multiplier, freshness]
    E[M3 exposure<br/>gross, net, delta, sector]
    S[M3 stress<br/>deterministic shocks]
    L[limits]
    H[M4 historical<br/>VaR, ES]
  end
  subgraph services
    R[M5 report<br/>warnings, provenance]
    A[CLI and read-only API]
  end
  F --> C --> V --> E --> S --> L --> R --> A
  E --> H --> R
  O --> V
  O --> S
```

The domain has no I/O. Adapters validate every document against a versioned schema at the
boundary. Details are in [docs/architecture.md](docs/architecture.md).

## What is and is not implemented

| Area | State |
|---|---|
| M1 consolidated account and position schema (holdings, pledged collateral, futures, options) | Implemented |
| M2 prices and multipliers with freshness and uncertainty rules | Implemented |
| M3 gross and net notional, sector concentration, delta exposure, deterministic shocks | Implemented |
| M4 historical risk with minimum data requirements | Implemented (delta-linear historical simulation) |
| M5 risk report with partial-account and stale-data warnings | Implemented |
| Read-only HTTP API (FastAPI) and CLI | Implemented, GET only, loopback by default |
| Fixture mode | Implemented and the default |
| Paper, sandbox and live read-only modes; credentialed broker adapters | **Not implemented**; these modes refuse to start |
| PostgreSQL persistence | **Not implemented**; the slice is stateless |
| Stretch goal: factor exposure and margin stress with account-level constraints | **Not implemented** |
| Margin, haircuts, corporate actions, currency and commodity segments | **Not modelled** |

Nothing about real broker APIs has been verified: payload shapes, quantity units, lot
sizes, expiry rules and rate limits must be checked against current official documentation
before any adapter is written. The snapshot format here is this project's own normalised
contract.

## Safety boundaries

- No order placement, modification, cancellation or funds movement exists anywhere in the
  code. The API exposes GET routes only.
- No credentials are read, stored or logged. `.env.example` lists names and defaults only.
- Fixtures are synthetic: invented symbols, ISINs, prices and positions. Do not add real
  holdings, account identifiers, broker responses or licensed market data to this tree.
- Logs carry a correlation id, counts and codes, never account aliases or payloads.

## Known issue: dependency advisories on Python 3.9

`pip-audit` (run on 2026-11-28) reports open advisories in several pinned packages,
including `starlette` and `anyio`, which the API uses. The installed versions are the
newest that support Python 3.9; the fixes need Python 3.10 or later. The API binds to
loopback, is read-only and serves synthetic data, but do not expose it beyond the local
machine in this state. Details and the remediation path are in
[docs/runbook.md](docs/runbook.md#dependency-advisories).

## Layout

```
config/      versioned risk configuration and stress scenario library
docs/        architecture, runbook, assumptions
examples/    example reports and a worked derivation
fixtures/    synthetic inputs and independently derived expected results
scripts/     fixture generator, secret scan, benchmark, validation report
src/cross_broker_risk/
  domain/    pure calculation: consolidation, valuation, exposure, stress, limits, historical
  adapters/  wire contracts, fixture provider, price history, option model
  services/  pipeline, report, CLI, API, config, observability
tests/       unit, contract, integration, scenarios
```

## Documentation

- [docs/architecture.md](docs/architecture.md): components, contracts, failure handling.
- [docs/runbook.md](docs/runbook.md): operating, configuring and troubleshooting.
- [docs/assumptions.md](docs/assumptions.md): conventions, methodology, reuse decision,
  what is unverified.
- [fixtures/README.md](fixtures/README.md): what the synthetic data contains.
- [examples/README.md](examples/README.md): the baseline report explained from its inputs.
