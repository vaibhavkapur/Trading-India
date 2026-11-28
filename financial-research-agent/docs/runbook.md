# Runbook

All commands run from the project directory. `PY` below stands for
`PYTHONPATH=src .venv/bin/python -m research_agent`.

## Setup and verification

```sh
make setup      # needs network once, to download the pinned wheels
make ci         # offline: fixture-check, lint, test, integration-test, security, demo, report
```

To install from a pre-downloaded wheel directory instead of the index:
`make setup WHEELHOUSE=path/to/wheels`.

`make ci` is expected to finish in under a minute and leaves the working tree unchanged except for
`reports/validation_report.*`, which carry a timestamp and timings.

## Configuration

Settings are environment variables; `make` targets also read an optional `.env` file. See
[.env.example](../.env.example). Invalid settings stop the process with exit code 2 and a JSON
error on stderr.

| Variable | Default | Notes |
|---|---|---|
| `TRADING_MODE` | `fixture` | `paper`, `sandbox`, `live_read_only` stop with `unsupported_capability` |
| `FRA_DB_PATH` | `.state/research.sqlite` | Local store |
| `FRA_MANIFEST` | `fixtures/filings/manifest.v1.json` | Corpus to ingest |
| `FRA_SOURCE_REGISTRY` | `config/source_registry.v1.json` | Allowlist of sources |
| `FRA_METRIC_CATALOG` | `config/metric_catalog.v1.json` | Recognized metrics and labels |
| `FRA_INSTRUMENT_MASTER` | `fixtures/instrument_master/instruments.v1.json` | Issuer and listing fixture |
| `FRA_GOLDEN` | `fixtures/golden/golden.v1.json` | Expected results for `evaluate` and `report` |
| `FRA_STALE_AFTER_DAYS` | `120` | Threshold for the `stale_input` flag |
| `FRA_LOG_LEVEL` | `WARNING` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `FRA_HOST`, `FRA_PORT` | `127.0.0.1`, `8710` | Loopback addresses only |

## Everyday commands

```sh
make ingest                                          # ingest FRA_MANIFEST into the local store
PY ingest --manifest path/to/manifest.json --strict  # exit 3 if any document is rejected
PY resolve NSE:ZENFIX --on 2025-06-30
PY documents --issuer NSE:ZENFIX --as-of 2025-06-30T18:00:00+05:30
PY search "why was tax expense understated" --issuer NSE:ZENFIX --as-of 2025-06-30T18:00:00+05:30
PY brief --issuer NSE:ZENFIX --as-of 2025-06-30T18:00:00+05:30 --period "Q4 FY2024-25" --format json
PY evidence <evidence_id>
PY health
PY reset                                             # delete the local store
make serve
```

Exit codes: `0` success, `1` evaluation or report failed, `2` error (JSON on stderr), `3` strict
ingest with rejections.

## API

| Method and path | Purpose |
|---|---|
| `GET /health` | Mode, versions, document counts, last ingestion run |
| `GET /v1/sources` | The source registry |
| `GET /v1/issuers?identifier=&on=` | Resolve an issuer ID, ISIN, `EXCHANGE:SYMBOL` or symbol |
| `GET /v1/documents?issuer=&as_of=` | Revisions published by `as_of` |
| `GET /v1/facts?issuer=&as_of=&metric=&period=&basis=` | Facts from revisions current at `as_of` |
| `POST /v1/search` | Point-in-time passage search |
| `POST /v1/briefs` | Build a brief |
| `GET /v1/briefs/{id}`, `GET /v1/briefs/{id}/markdown` | Fetch a stored brief |
| `GET /v1/evidence/{id}?as_of=` | Fetch and re-verify one evidence item |
| `GET /v1/ingestion-runs`, `GET /v1/metrics` | Run reports and counters |

Ingestion is a CLI action only.

## Reading ingestion results

Each document gets one outcome.

| Outcome | Meaning | Action |
|---|---|---|
| `ingested` | Stored, parsed where possible | Check `diagnostics` for extraction warnings |
| `unchanged` | Same revision delivered again | None |
| `inaccessible` | Stored without content; `code` says why | See below |
| `rejected` | Not stored; `code` says why | Fix the manifest entry and rerun |

| Code | Cause | Recovery |
|---|---|---|
| `source_not_allowlisted` | Source, kind or URL is not in the registry | Use an allowlisted source. Do not widen the registry without confirming data rights |
| `permission_denied` | Source is registered but disabled, or corpus is not synthetic | Not available in fixture mode |
| `conflict` | A stored revision was re-delivered with different bytes or metadata, or a revision's predecessor is missing | Publish a new revision number; ingest predecessors first. A rerun recovers out-of-order delivery |
| `integrity_mismatch` | File bytes do not match the manifest SHA-256 | Obtain the correct file or correct the manifest, then rerun |
| `content_missing` | File named by the manifest is absent | Supply the file and rerun; the revision is then ingested |
| `http_403` and similar | The manifest recorded that the source refused access | None in fixture mode; briefs flag the document |
| `invalid_input` | Unknown issuer, path outside the manifest directory, file over 5 MB | Fix the entry |

Diagnostics on an ingested document (`unit_unknown`, `unit_ambiguous`, `unsupported_currency`,
`basis_unknown`, `period_unknown`, `period_after_publication`, `duplicate_metric_row`,
`duplicate_period_column`, `number_unparseable`, `unsupported_media_type`) mean some or all of its
tables produced no values. They appear as warning flags on any brief that uses the document.

Reruns are safe: ingesting the same manifest again changes nothing.

## Reading a brief

- `supported`: a value, with evidence. Open the cited quote to check it.
- `contradiction`: current documents disagree. No value is given; both figures are cited. Check
  whether one document is stale, as when a presentation predates a restatement.
- `missing`: no value, with a reason. `document_inaccessible:<id>` means a filing that could cover
  the period was unreadable.
- `not_meaningful`: a ratio with a non-positive denominator.

Flags marked `critical` (`contradiction`, `inaccessible_document`, `no_documents`) mean the brief is
incomplete or internally inconsistent for the affected items.

## Failure handling

| Symptom | Cause | Action |
|---|---|---|
| `storage_unavailable` (HTTP 503, exit 2) | Store missing, locked or unreadable | Run `make ingest`; check `FRA_DB_PATH` and file permissions |
| `unsupported_schema_version` at start | Store or input file written for another schema version | Use a matching build, or `PY reset` and re-ingest |
| `integrity_error` when building a brief | Stored bytes, canonical text or a fact no longer match the cited source | Treat the store as corrupt: `PY reset`, then re-ingest from the manifest |
| `integrity_error` after a parser change | Canonical text rendering changed | Re-ingest; stored citations refer to the old rendering |
| `ambiguous_instrument` (HTTP 409) | A bare symbol matches more than one issuer | Use `EXCHANGE:SYMBOL`; candidates are in the error details |
| `stale_input` flag | Newest readable document is older than the threshold | Ingest newer filings, or accept and report the age |

The store is a single SQLite file and can be rebuilt from the manifest and documents at any time.
Back up by copying the file while no ingest is running.

## Changing fixtures, contracts or dependencies

```sh
make fixtures        # regenerate fixtures/ from scripts/generate_fixtures.py (seed 20261128)
make contracts       # regenerate contracts/*.schema.json after an intended model change
make demo            # regenerate examples/
make lock            # print the installed versions, to update requirements.lock by hand
make audit           # vulnerability audit of requirements.lock; needs network
```

`make fixture-check` fails when generated files and generators disagree. Do not hand-edit files
under `fixtures/`, `contracts/` or `examples/`.

### Dependency audit status

Last run: 28 November 2026, `pip-audit` with `--no-deps` against the PyPI advisory database.
Result: **fails**, eight advisories in three packages.

| Package | Locked | Advisories | Fixed in |
|---|---|---|---|
| `anyio` | 4.12.1 | PYSEC-2026-4024, PYSEC-2026-4025 | 4.14.2 |
| `starlette` | 0.49.3 | PYSEC-2026-161, PYSEC-2026-248, PYSEC-2026-249, PYSEC-2026-2280, PYSEC-2026-2281 | 1.0.1 to 1.3.1 |
| `pytest` | 8.4.2 | PYSEC-2026-1845 | 9.0.3 |

None of the fixed versions installs on Python 3.9. To resolve: use Python 3.10 or later, raise the
ranges in `pyproject.toml`, reinstall, run `make ci`, and replace `requirements.lock` with the
output of `make lock`. The advisories were not suppressed, so `make audit` keeps failing until then.
It is not part of `make ci` because it needs network access.

## Continuous integration

`.github/workflows/financial-research-agent.yml` at the repository root installs the lock file and
runs `make ci` in a network namespace with no interfaces, following the sibling projects. It has not
been executed yet. Its runner's Python is newer than 3.9.6, so its first run is also the first run
of this code on another interpreter. The only related check made was that every pinned version has
a Linux x86-64 wheel for CPython 3.12; nothing was installed or run there.
