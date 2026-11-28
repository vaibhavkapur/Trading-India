# Indian Market Intelligence Agent

Generate a dated Indian market brief from synthetic RBI bulletins, exchange disclosures, company releases, economic announcements and desk reports. Each headline quotes a source passage and carries its publication date. The brief shows facts, opinion, unverified reports and coverage warnings.

## Quickstart

From this directory, run these commands with Python 3.9 or later, SQLite support, IANA time zone data and Make.

```sh
make setup
make demo
make test integration-test report
```

The demo runs as of **26 November 2026 at 17:00 IST**. It prints six headlines. The issuer and desk report the same INR 12.40 crore profit, so one headline carries both citations in JSON. The plant rumor appears under Unverified. Five of six registered sources have fresh checks. The absent BSE fixture triggers a coverage warning. [Example brief](examples/daily-brief.txt) · [Validation report](examples/validation.json)

## Run a different edition

```sh
export PYTHONPATH=src
python3 -m market_intelligence brief --as-of 2026-11-26T17:00:00+05:30 --watch saffron-motors --format text
python3 -m market_intelligence replay --from 2026-11-26 --through 2026-11-27
python3 -m market_intelligence tick --now 2026-11-26T17:01:00+05:30
make status
```

JSON is the default output. Replay writes one edition per line. Each edition has a run key, a snapshot ID and citations with the exact quote, source, publication time and document hash. Use the snapshot ID to replay another cutoff from the local archive. The runbook describes the scheduler and recovery commands. [Runbook](docs/runbook.md)

## How a brief is built

```mermaid
flowchart LR
    A[Registered RSS and JSON fixtures] --> B[Validate rights, times and evidence]
    B --> C[(SQLite snapshot)]
    C --> D[Retrieve as of cutoff]
    D --> E[Group copies and classify stories]
    E --> F[Cited brief and announced calendar]
    C --> G[Source freshness checks]
    G --> F
```

The five milestones and watchlist/evaluation stretch goal run locally. Watchlists select stories linked to a requested instrument. The fixture evaluation checks quotation grounding, story novelty, classification and timing against a two-day oracle. SQLite and deterministic extraction keep the demo independent of external services. PostgreSQL, hosted LLMs, live feeds and broker connections are outside the implemented scope. [Architecture](docs/architecture.md) · [Assumptions and source checks](docs/assumptions.md)

## Verification

`make setup-dev` installs the pinned Ruff tool into a local virtual environment. `make ci` runs lint and formatting checks, static security and dependency checks, a credential scan, unit/contract/scenario/integration tests, the demo and the report. For offline tool setup, supply the pinned wheel in a local wheelhouse. [Offline setup and operations](docs/runbook.md)
