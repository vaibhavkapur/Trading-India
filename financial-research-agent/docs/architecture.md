# Architecture

## Layers

```text
src/research_agent/
  domain/     contracts and pure rules: models, units, periods, ids, error codes
  services/   use cases: registry, ingestion, extraction, point-in-time selection,
              search, brief, evidence verification, rendering, evaluation
  adapters/   everything replaceable: SQLite store, parsers, fixture fetcher,
              hashing embedder, instrument master fixture
  api.py      FastAPI application (read-mostly, loopback)
  cli.py      command line: ingest, brief, search, demo, report, serve
```

Services depend on ports, not adapters: `Store` (`services/ports.py`), `DocumentFetcher`,
`Embedder` and `InstrumentResolver`. `container.py` is the only place that chooses
implementations.

## Contracts

All contracts are Pydantic models in `domain/models.py`, carry `schema_version`, forbid unknown
fields and are frozen. Their JSON Schemas are snapshotted in `contracts/`; a test fails if a model
changes without its snapshot.

| Contract | Key fields | Invariants enforced by the model |
|---|---|---|
| `Document` | `source_url`, `published_at`, `period_end`, `hash`, `revision`, `supersedes`, `status` | An available document has a content hash; an inaccessible one has a reason |
| `FinancialFact` | `unit`, `basis`, `period`, `value`, `reported_text`, `reported_scale`, `precision`, `evidence_id` | Exactly one of `value` and `missing_reason`; amounts are decimals, never floats |
| `Evidence` | `version_id`, `hash`, `start`, `end`, `quote`, `locator` | A character span of the revision's canonical text |
| `ResearchClaim` | `evidence_ids`, `status`, `value`, `observations`, `inputs`, `reason` | A claim with a value must be supported and cite evidence; a contradiction lists both sides; a missing claim states why |
| `ResearchBrief` | `request`, `claims`, `flags`, `evidence`, `documents` | No document published after `as_of`; every cited evidence item is included |

Amounts serialize as decimal strings. Timestamps are stored in UTC and shown in Asia/Kolkata in
rendered briefs. Inputs without an explicit UTC offset are rejected.

Errors use one envelope, `{"error": {"code", "message", "correlation_id", "details"}}`, with
these codes: `invalid_input`, `unsupported_schema_version`, `unsupported_capability`,
`permission_denied`, `source_not_allowlisted`, `source_unavailable`, `integrity_error`,
`ambiguous_instrument`, `not_found`, `conflict`, `storage_unavailable`. A `stale_input` code is
reserved; staleness is currently reported as a flag on the brief, not as an error.

## Source registry

`config/source_registry.v1.json` lists each source with its HTTPS URL prefixes, the document kinds
it may supply, and an access setting. Authorization requires an exact source ID, an allowed kind,
and a URL whose host equals the prefix host and whose path starts with the prefix path. URLs with
credentials, ports, uppercase or non-ASCII hosts, traversal, double encoding or empty path segments
are rejected. The NSE and BSE entries exist with `access: "disabled"`, so a manifest that names
them fails with `permission_denied`.

## Ingestion

Input is a manifest (`fixtures/filings/manifest.v1.json`) that must declare `synthetic: true`. Each
entry gives the document ID, revision, issuer, source, publication and observation times, media
type, relative path and SHA-256.

- **Revision identity** is `document_id@revision`. Revision *n* must name revision *n-1* in
  `supersedes`, keep its issuer and kind, and not be published earlier.
- **Immutability.** Re-delivering a stored revision with identical bytes and metadata is
  `unchanged`. Different bytes or metadata under the same identity is rejected with `conflict`.
- **Integrity.** Bytes whose SHA-256 differs from the manifest are never parsed; the revision is
  stored as inaccessible with `integrity_mismatch`.
- **Inaccessible documents.** An entry marked unavailable, or whose file is missing, is stored
  without content and with its reason. It can be replaced when readable content arrives.
- **Isolation.** A bad entry is rejected on its own and the run continues. An invalid manifest is
  refused before anything is written. Each revision and everything derived from it is written in
  one transaction.

## Parsing and canonical text

`adapters/parsers.py` turns HTML (standard-library parser) or plain text with pipe tables into a
canonical text plus tables and passage blocks. Table rows are rendered one per line as
`| label | value | value |`. Header rows are combined per column and `colspan`/`rowspan` are
expanded, capped at 60. Script, style and head content is dropped. PDF and other media types fail
with `unsupported_media_type`; the document keeps its provenance and yields no facts.

Every citation is a span of this canonical text. Because the text is derived deterministically from
the hash-pinned bytes, verification can re-derive it and compare.

## Fact extraction

`services/extraction.py` reads tables whose row labels match the metric catalog.

- **Metric.** Labels are normalized (enumerators, row formulas and unit hints removed) and matched
  exactly against catalog aliases. There is no fuzzy matching. Two rows for one metric in a table
  are both skipped with `duplicate_metric_row`.
- **Period.** A column header must contain one duration and one date, for example
  `Quarter ended 31.03.2025 (Audited)`. Columns with two dates, no duration, or a period ending
  after the document's publication date are skipped.
- **Unit.** The caption, column headers and nearby text must declare exactly one INR scale. No
  declaration, two different scales or a foreign currency means no facts from that table.
  Per-share metrics are not scaled.
- **Basis.** `standalone`, `consolidated`, or `unknown` when the table does not say or says both.
- **Numbers.** Indian and western digit grouping; parentheses or a minus sign mean negative; `-`,
  `NA` and empty cells are missing; `Nil` is zero; anything else is recorded as unparseable.
  Conversion to rupees is exact decimal arithmetic with inexact results trapped.

## Point-in-time selection

A revision is knowable at `as_of` when `published_at <= as_of`. Within a revision chain the latest
knowable readable revision is current, earlier ones are superseded history, and a later unreadable
one is reported as inaccessible. The filter is applied in the storage query, again in
`services/point_in_time.py`, and once more by the `ResearchBrief` model.

## Search

Each passage and table row is a chunk. Queries are scored two ways over the current revisions:
BM25 over tokens, and cosine similarity of 256-dimension hashed character-trigram vectors. The two
rankings are combined by reciprocal rank fusion (k = 60) with deterministic tie-breaks. Hits with
identical text are collapsed: the text keeps the position of its best-ranked occurrence and quotes
its most recently published one.

The vector channel is a spelling-similarity signal, not semantic search. On the nine golden
queries the lexical channel alone ranks slightly better than the fusion.

## Research brief

For each requested metric and period, `services/brief.py` collects the facts on the requested basis
from current revisions.

- Values that agree within half a unit of the coarser figure's last printed digit are **supported**;
  the most precise one is stated and all are cited.
- Values that disagree are a **contradiction**; no value is stated and both are cited.
- Otherwise the claim is **missing**, with a reason: blank or unparseable in the source, reported
  only on another basis, blocked by an inaccessible document, or no evidence.

Derived claims (year-on-year growth, net profit margin) are computed only from supported inputs,
rounded half-even to two decimals, and cite their inputs. A non-positive denominator gives
`not_meaningful`. Topics are answered with up to two quoted passages that share a query term.

Flags: `contradiction`, `restatement`, `missing_data`, `inaccessible_document`, extraction
diagnostics such as `unit_unknown`, `stale_input` and `no_documents`.

Before returning, the service checks that each cited quote is the stated span of canonical text
re-derived from stored bytes matching the document hash, and that each cited value equals its
printed figure times its declared unit. A failure raises `integrity_error`. The brief ID is a hash
of the brief's content, so the same request over the same data gives the same ID.

`services/render.py` produces Markdown with `[E#]` markers and includes `citation_problems`, an
independent check that every rendered figure carries a marker that resolves to evidence.

## Storage

SQLite, one file, schema version in `PRAGMA user_version`. Tables: `documents` (with raw bytes and
canonical text), `facts`, `evidence`, `chunks`, `ingestion_runs`, `briefs`, `counters`. Reads open
the file read-only, so a query never creates a store. A store written by a newer schema is
refused.

The plan's target stack names PostgreSQL/pgvector. That adapter is not implemented; the `Store`
port is where it would go. At this corpus size search scores all current chunks in Python.

## Observability

- JSON log lines on stderr with a correlation ID; values of credential-like keys are redacted.
- The API accepts or generates `X-Correlation-ID` and returns it on every response and error.
- Counters in the store for ingestion outcomes and reasons, briefs, claim statuses, flags and
  searches, exposed at `GET /v1/metrics` and `research_agent health`.
- `GET /health` reports mode, registry and catalog versions, document counts by status, the newest
  publication time and the last ingestion run. `GET /v1/ingestion-runs` lists run reports.

## Security boundaries

- No network client exists in the package. Ingestion reads files beneath the manifest directory
  only, with a 5 MB limit.
- The API binds to loopback only and has no authentication. Ingestion is not exposed over HTTP.
- No credentials are needed or read. Configuration that requests an unimplemented mode stops the
  process.
- All data in the repository is generated. Synthetic issuers use `.example` domains and ISINs with
  the `ZZ` prefix.
