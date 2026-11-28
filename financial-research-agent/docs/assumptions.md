# Assumptions, limits and what was checked

The machine-readable register is [config/assumptions.v1.json](../config/assumptions.v1.json); it is
exported with every validation report. This page explains the entries that need context.

## Scope decisions

- **Fixture mode only (A1, A2).** `TRADING_MODE=fixture` is the only implemented mode. There is no
  network fetcher. NSE and BSE appear in the source registry as disabled entries so that the
  allowlist mechanism is exercised without contacting them.
- **Data rights (A3).** The terms under which exchange and company filings may be collected,
  stored, transformed and summarized were not reviewed. A real source must not be enabled until
  that is done against current official documentation. Nothing in this repository was obtained
  from NSE, BSE, SEBI, MCA or any company.
- **Storage (A8).** The plan's target stack is PostgreSQL/pgvector. This build uses SQLite behind a
  storage port so that every check runs offline with no services. A PostgreSQL adapter was not
  written because no database was available to test it against.
- **No language model (A9, A10).** Extraction is rule-based and the vector channel is hashed
  character trigrams. A brief therefore contains only quoted text and arithmetic on quoted
  figures. The cost is coverage: only labels listed in the metric catalog are recognized, and
  search does not understand synonyms.

## Interpretation rules

- **Knowable time (A4).** A document is visible to a query when `published_at <= as_of`.
  `observed_at` and `ingested_at` are kept as provenance but do not gate visibility, so history can
  be backfilled. The consequence is that `published_at` in the manifest is trusted; a wrong value
  would misplace a document in time. Changing it for a stored revision is rejected.
- **Financial year (A5).** Labels such as `Q4 FY2024-25` assume April to March. Stored period keys
  use the end date printed in the column header and do not depend on that.
- **Blanks and units (A6).** `-`, `NA` and empty cells are missing, not zero. `Nil` is zero. Money
  is valued only when the table declares one INR scale. An undeclared basis is `unknown` and is
  not used to answer a standalone or consolidated request.
- **Agreement (A7).** Two figures agree when they differ by at most half a unit in the last printed
  digit of the coarser one. `5,116.1` crore and `5,11,608.03` lakh agree; the brief states the
  more precise figure and cites both.
- **Citations (A14).** A citation is a span of canonical text rendered from the source bytes.
  Table cells cite their whole row, with a locator naming the column.

## Dependencies on other projects

**Instrument master (A11).** The plan lists the instrument master service as a prerequisite and
allows a versioned fixture contract in its place. This project defines its own consumer fixture,
`instrument-master.cash-equity.v1`: issuers, and NSE/BSE cash listings with effective dates.

`instrument-master-service` in this repository now publishes a real v1 lookup contract. It
identifies venue listings (`im1:NSE:CASH:EQ:isin-...`), has no issuer entity, and validates ISIN
check digits. This project's fixture was not derived from that contract and was not tested against
it. Connecting the two needs an adapter behind `InstrumentResolver` and a rule for grouping
listings into issuers, most likely by ISIN. The synthetic ISINs here use a `ZZ` prefix and would
need valid check digits first.

## Reused foundations

The plan asks that existing GitHub foundations be inspected before reuse. The `Trading-Agentic`
repository was downloaded on 28 November 2026 (commit `a7ebecb`, branch `main`) and its
`financial-research-agent` and `financial-intelligence-rag-platform` directories were read (A12).

- Both are standard-library Python with SQLite and work in US dollars.
- The archive contains no licence file, so no code or data was copied from it.
- Ideas taken as design input only: hash-addressed documents and a claim/evidence split.

No SAAT asset or infrastructure was used or assumed.

## Synthetic data

`scripts/generate_fixtures.py` writes the filings, the manifest and the golden corpus from seed
`20261128`. It uses the standard library only and does not import the package it grades: it formats
numbers and computes expected rupee values with its own integer arithmetic.

| Issuer | Documents | What they exercise |
|---|---|---|
| Zentara Fixture Industries (`NSE:ZENFIX`, `BSE:599001`) | FY2024 Q4 results on two exchanges; FY2025 Q4 results and a restated revision; an investor presentation in crore; FY2026 Q1 results; a PDF annual report | Lakh and crore, duplicate filings, restatement, a stale presentation that contradicts the restated figures, a later filing, an unsupported media type |
| Kaveri Demo Foods (`NSE:KAVDEMO`) | FY2025 Q4 results; FY2026 Q1 results marked inaccessible | Crore tables, a blank cell, a loss-making quarter, an unreadable filing, a symbol change |
| Nilgiri Sample Traders (`NSE:NILSAMP`) | Plain-text results; a copy on an unlisted mirror | Undeclared unit and basis, an unparseable cell, a source outside the allowlist, a symbol shared with another issuer |

Names, figures and domains are invented. Any resemblance to a real company is unintended.

## What was verified, and how

All of the following were run on Python 3.9.6, macOS arm64, on 28 November 2026.

| Check | Result |
|---|---|
| `ruff check`, `ruff format --check` | Pass |
| Unit, contract, integration and scenario tests | 340 pass |
| Golden extraction | 545 of 545 facts exact |
| Citation verification | 545 of 545 quotes match their source hash and contain the printed figure |
| Retrieval, nine golden queries | Expected passage in the top 3 for all nine in each channel; MRR 0.83 hybrid, 0.89 lexical, 0.81 vector |
| Five required scenarios | Pass |
| Mutation spot check | Four deliberate breakages (rounding tolerance, point-in-time filter, hash check, blank handling) were each caught by the suite |
| Offline security scan | No findings |
| `make setup` and `make ci` from a clean copy with a fresh virtual environment | Pass; regenerated `examples/` byte-identical |
| Pinned versions available as Linux x86-64 wheels for CPython 3.12 | Yes for all 24; nothing was installed or run there |
| `pip-audit` | **Fails**: eight advisories, see below |

Timings in the validation report are single-process wall-clock observations on this corpus (10
documents, 545 facts, 193 chunks). They are not targets and say nothing about larger corpora.

## Known issues

**K1: known vulnerabilities in locked dependencies.** `make audit` reports eight advisories in
`anyio` 4.12.1, `starlette` 0.49.3 and `pytest` 8.4.2. The table and the steps to resolve it are in
the [runbook](runbook.md#dependency-audit-status). No fixed version installs on Python 3.9.

By reading the advisories: they concern rebuilding request URLs from the Host header and path,
limits when parsing URL-encoded forms, `StaticFiles` on Windows, `HTTPEndpoint` method dispatch,
AnyIO TLS name checks and process pools, and pytest's shared temporary directory. This code logs
the request path, does not parse forms, serve static files, use `HTTPEndpoint`, open TLS
connections or use process pools, and binds to loopback. That assessment was not tested, and it
would not hold if the API were exposed beyond the local machine.

## Not verified

- Real filings: no NSE, BSE or company document was fetched or parsed. Real layouts, PDFs, XBRL
  and scanned documents are untested.
- Brokers: no broker, exchange or market-data API was contacted; there are no broker tests.
- PostgreSQL/pgvector: not implemented.
- Other interpreters and platforms: only Python 3.9.6 on macOS arm64 was run.
- Continuous integration: the workflow file was never executed.
- `instrument-master-service` compatibility: not tested.
- Retrieval quality beyond the nine synthetic queries.
- Lock file hashes: versions are pinned, artifact hashes are not (A15).
- Concurrency: one writer at a time was assumed; simultaneous ingests were not tested.
