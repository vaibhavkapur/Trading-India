# Indian Financial Research Agent

Source-grounded company research over NSE/BSE-style filings. Every figure in a research brief is
quoted from a hash-pinned document revision that was already published at the brief's as-of time,
and anything the documents do not support is reported as missing, contradictory or inaccessible
instead of being filled in.

This build runs in **fixture mode only**, on generated synthetic filings, offline. It does not
fetch from NSE, BSE or any company site, uses no language model, and is not investment advice.
See [Implemented and planned](#implemented-and-planned) and [Known issues](#known-issues).

## Quickstart

Requires Python 3.9 or later and `make`. `make setup` downloads pinned wheels; everything after it
runs without network access.

```sh
make setup              # create .venv and install requirements.lock
make demo               # ingest the synthetic corpus in a throwaway store and walk through the scenarios
make ci                 # fixture check, lint, tests, security scan, demo and validation report
```

To use the store yourself:

```sh
make ingest
PYTHONPATH=src .venv/bin/python -m research_agent brief \
  --issuer NSE:ZENFIX --as-of 2025-06-30T18:00:00+05:30 \
  --period "Q4 FY2024-25" --period FY2024-25 --topic dividend
make serve              # http://127.0.0.1:8710/health, schema at /openapi.json
```

`--as-of` needs an explicit UTC offset. Change it to `2025-05-31T18:00:00+05:30` to get the answer
as it stood before the restated results were filed.

| Target | What it does |
|---|---|
| `make setup` | Create `.venv` and install the pinned dependencies |
| `make lint` | `ruff check` and `ruff format --check` |
| `make test` | Unit and contract tests |
| `make integration-test` | Integration and scenario tests against a real SQLite store |
| `make security` | Offline scan for secrets, real-data markers and dependency pin drift |
| `make fixture-check` | Fixtures and contract schemas match their generators |
| `make demo` | Offline walkthrough; rewrites `examples/` |
| `make report` | Writes `reports/validation_report.json` and `.md` |
| `make ci` | All of the above |
| `make audit` | Vulnerability audit of the lock file (needs network; see [Known issues](#known-issues)) |

## How it works

```mermaid
flowchart LR
    R[Source registry<br/>allowlist] --> I[Ingestion<br/>hash-pinned manifest]
    IM[Instrument master<br/>fixture contract] --> I
    I --> P[Parsers<br/>canonical text + tables]
    P --> X[Fact extraction<br/>basis, period, INR unit]
    P --> C[Passage chunks]
    X --> S[(SQLite store<br/>immutable revisions)]
    C --> S
    S --> PIT[Point-in-time<br/>selection]
    PIT --> H[Hybrid search<br/>BM25 + hashed trigrams]
    PIT --> B[Brief builder<br/>claims and flags]
    H --> B
    B --> V[Evidence verification<br/>against source hash]
    V --> O[Cited brief<br/>JSON and Markdown]
```

1. **Source registry.** A document is accepted only if its source and HTTPS URL prefix are
   allowlisted for its document kind. Real exchange sources are listed but disabled.
2. **Ingestion.** A manifest names each document revision, its publication time and the SHA-256 of
   its bytes. Revisions are immutable; a restatement is a new revision that supersedes the old one.
   Unreadable documents are stored as inaccessible with a reason.
3. **Parsing and extraction.** HTML and plain-text tables become facts with a period, a basis
   (standalone, consolidated or unknown) and an exact rupee value. A table that does not declare
   one INR unit yields no values.
4. **Point in time.** A query sees only revisions published at or before its as-of instant.
5. **Brief.** Reported figures, year-on-year growth, net margin and quoted passages, each with
   evidence. Disagreeing sources, restatements, missing data and unreadable filings become flags.
6. **Verification.** Before a brief is returned, each quote is re-derived from the stored bytes and
   each value is re-derived from its quote. A mismatch stops the brief.

More detail: [architecture](docs/architecture.md) · [runbook](docs/runbook.md) ·
[assumptions and limits](docs/assumptions.md).

## What the tests prove

`make ci` runs 340 tests and writes a [validation report](reports/validation_report.md). The five
scenarios the plan requires are asserted directly in
[tests/scenarios/test_required_scenarios.py](tests/scenarios/test_required_scenarios.py):

| Scenario | How it is checked |
|---|---|
| Every numeric claim cites evidence | A numeric claim without evidence cannot be constructed; each cited quote is re-verified against its source hash; derived figures are recomputed from their cited inputs |
| Lakh/crore conversion exact | Every stored value equals the printed figure times its declared unit, recomputed with independent rational arithmetic; the same figure in lakh and in crore reconciles |
| No future filing in historical report | Briefs and searches at instants just before, at and after each publication time never contain a later document; a store that never saw later filings gives a byte-identical brief |
| Restatement preserves prior version | Both revisions stay stored with their own hash and facts; the earlier as-of still returns the original figure; the later one cites both in a restatement flag |
| Inaccessible document flagged, not hallucinated | A blocked filing raises a critical flag and every figure for its period is reported missing with no evidence |

Extraction is graded against 545 golden facts written by a generator that does not import this
package. Retrieval is measured on nine synthetic queries; that is a regression guard, not an
estimate of quality on real filings.

## Implemented and planned

| Area | Implemented | Planned, not built |
|---|---|---|
| Modes | `TRADING_MODE=fixture` | `paper`, `sandbox`, `live_read_only` stop with `unsupported_capability` |
| Sources | Allowlist registry; synthetic `.example` sources | Fetching from NSE, BSE or company sites, pending a review of their terms |
| Documents | HTML and plain-text tables | PDF, XBRL and scanned documents are stored with provenance but not parsed |
| Extraction | Rule-based, exact alias matching, ten metrics | Model-assisted extraction; segment, balance-sheet and cash-flow items |
| Search | BM25 plus hashed character trigrams, reciprocal rank fusion | A learned embedding model |
| Storage | SQLite behind a storage port | PostgreSQL/pgvector adapter from the plan's target stack |
| Instrument master | This project's own issuer-keyed fixture contract | Adapter for `instrument-master-service`'s v1 lookup contract |
| API | Loopback-only FastAPI, no authentication | Authentication and any non-local deployment |
| CI | Offline `make ci`; workflow file added | The workflow has never been executed |

## Known issues

- `make audit` reports eight known vulnerabilities in the locked versions of `anyio`, `starlette`
  and `pytest`. No fixed release of those packages installs on Python 3.9, the only interpreter this
  was built and tested on. Moving to a newer Python and regenerating the lock is the fix; it has not
  been done or tested. Details are in [docs/assumptions.md](docs/assumptions.md#known-issues).
- Everything here was run on Python 3.9.6 on macOS arm64 only.

## Layout

```text
config/       source registry, metric catalog, assumptions register
contracts/    JSON Schema snapshots of the public contracts
docs/         architecture, runbook, assumptions
examples/     briefs produced by `make demo`
fixtures/     synthetic filings, instrument master fixture, golden corpus
reports/      validation report produced by `make report`
scripts/      fixture generator, contract exporter, security scan
src/          the research_agent package
tests/        unit, contract, integration and scenario tests
```
