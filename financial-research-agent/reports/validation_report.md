# Validation report

Generated 2026-11-28T09:05:03.200731Z by `make report` (version 0.1.0, mode `fixture`). Overall result: **PASS**.

The report contains synthetic fixture data only: no credentials, account identifiers or licensed data.

## Required scenarios

| Scenario | Result | Evidence |
|---|---|---|
| every numeric claim cites evidence | PASS | numeric claims checked 40, citation problems 0 |
| lakh crore conversion exact | PASS | checked 440, inexact 0, lakh 393, crore 47 |
| no future filing in historical report | PASS | briefs checked 4, future documents in briefs 0, future passages in search 0 |
| restatement preserves prior version | PASS | prior revision stored True, prior revision cited after restatement True |
| inaccessible document flagged not hallucinated | PASS | flag raised True, numeric claims for inaccessible period 0 |

## Extraction and citations against the golden corpus

- Golden facts: 545; extracted: 545; exact matches: 545 (precision 1.0, recall 1.0).
- Evidence verified against the source hash: 545 of 545; quote contains the reported figure: 545 of 545.
- Document outcomes: ingested 9, inaccessible 1, rejected 1 (mismatches against golden: 0).
- Rerun of the same manifest: ingested 0, unchanged 10, inaccessible 0, rejected 1.

## Retrieval

Rank of the expected passage for each golden query, searched as of the query's own point in time. The query set is small, so these figures describe this corpus and are not a general quality estimate.

| Channel | Queries | Recall@1 | Recall@3 | Recall@5 | MRR |
|---|---|---|---|---|---|
| lexical | 9 | 0.7778 | 1.0 | 1.0 | 0.8889 |
| vector | 9 | 0.6667 | 1.0 | 1.0 | 0.8148 |
| hybrid | 9 | 0.6667 | 1.0 | 1.0 | 0.8333 |

## Brief scenarios

| Scenario | Result | Claims | Flags |
|---|---|---|---|
| zenfix_before_restatement | PASS | supported 18 | none |
| zenfix_after_restatement | PASS | supported 14, contradiction 2, missing 2 | contradiction, missing_data, restatement |
| kavdemo_inaccessible_filing | PASS | missing 10, supported 8 | inaccessible_document, missing_data |
| nilsamp_undeclared_unit_and_basis | PASS | missing 9 | basis_unknown, missing_data, number_unparseable, unit_unknown |

## Performance observations

Single-process wall-clock timings on the fixture corpus. Observations, not service-level targets.

- Workload: seed 20261128, documents 10, facts 545, chunks 193.
- Ingest the corpus: 435.143 ms.
- Hybrid search: median_ms 13.79, max_ms 16.031, runs 15.
- Build a brief: median_ms 62.852, max_ms 74.772, runs 15.
- Environment: Python 3.9.6, SQLite 3.51.0, macOS-26.5.1-arm64-arm-64bit, embedder `hash-char3-256`.

## Assumptions

- **A1** (decision): Only TRADING_MODE=fixture is implemented. paper, sandbox and live_read_only fail closed with unsupported_capability because this project has no broker or exchange integration.
- **A2** (decision): No network fetcher exists. Real NSE and BSE sources are registered but disabled; all ingested documents are generated fixtures under reserved .example URLs.
- **A3** (unverified): Exchange and company terms for collecting, retaining, deriving from and applying AI to filings were not reviewed. They must be checked against current official documentation before any real source is enabled.
- **A4** (decision): A document is knowable at an as-of instant when its published_at is at or before that instant. observed_at and ingested_at are stored as provenance but do not gate availability, so backfilled history remains usable.
- **A5** (decision): Period labels such as 'Q4 FY2024-25' assume an April-March financial year. Stored period keys use the explicit end date printed in each column header and do not depend on that assumption.
- **A6** (decision): Blank cells ('-', 'NA', empty) are stored as missing values, never zero. 'Nil' is read as zero. A table with no explicit INR unit declaration yields no values, and an undeclared basis is stored as 'unknown'.
- **A7** (decision): Two reported values agree when they differ by no more than half a unit in the last printed digit of the coarser one; otherwise the brief reports a contradiction and asserts no value.
- **A8** (decision): Storage is SQLite behind a storage port so the demo and CI run offline with no services. The PostgreSQL/pgvector adapter named in the plan's target stack is not implemented.
- **A9** (decision): The vector channel uses deterministic hashed character trigrams, not a learned embedding model, so results are reproducible offline. It is a lexical-similarity signal, not semantic search.
- **A10** (decision): Extraction is rule-based with exact alias matching from config/metric_catalog.v1.json. No language model is used anywhere, so a brief contains only quoted or arithmetically derived content.
- **A11** (unverified): The instrument-master dependency (project 26) is represented by this project's own issuer-keyed consumer fixture, instrument-master.cash-equity.v1, covering NSE/BSE cash equities. It was not derived from or tested against instrument-master-service's v1 REST lookup contract, which identifies venue listings (im1:...) rather than issuers and validates ISIN check digits. Synthetic ISINs here use the ZZ prefix and their check digits are not validated.
- **A12** (verified): The Trading-Agentic repository (commit a7ebecb on main, inspected 2026-11-28) contains no licence file. Its financial-research-agent and financial-intelligence-rag-platform were read for design only; no code or data was copied.
- **A13** (decision): The API has no authentication and refuses to bind to anything but loopback. It serves synthetic data on a single machine.
- **A14** (decision): Citations point into a canonical text rendered deterministically from the hash-pinned source bytes. Changing the parser's rendering requires re-ingestion; verification detects the mismatch and fails closed.
- **A15** (decision): requirements.lock pins exact versions but not artifact hashes. Installation uses binary wheels only.
- **A16** (unverified): The GitHub Actions workflow follows the sibling projects' offline pattern but has never been executed. Its runner uses a newer Python than the 3.9.6 interpreter on which every result here was produced.

## Known issues

- **K1** (open, found 2026-11-28): `make audit` (pip-audit against the PyPI advisory database) reports 8 known vulnerabilities in the locked versions: anyio 4.12.1 (PYSEC-2026-4024, PYSEC-2026-4025; fixed in 4.14.2), starlette 0.49.3 (PYSEC-2026-161, PYSEC-2026-248, PYSEC-2026-249, PYSEC-2026-2280, PYSEC-2026-2281; fixed across 1.0.1 to 1.3.1) and pytest 8.4.2 (PYSEC-2026-1845; fixed in 9.0.3). No fixed release of these packages installs on Python 3.9, the only interpreter available when this was built, so the lock cannot be moved to fixed versions without a newer Python and a re-run of the whole suite. The advisories concern Host-header and path handling when rebuilding request URLs, form-parsing limits, StaticFiles on Windows, HTTPEndpoint method dispatch, AnyIO TLS name checks and process pools, and pytest's shared temporary directory. This code does not call those features directly and the API binds to loopback only, but exposure was assessed by reading the advisories, not by testing.

## Not verified

- No real NSE, BSE or company document was fetched or parsed; behaviour on real filing layouts, PDFs and XBRL is untested.
- No broker, exchange or market-data API was contacted. There are no broker tests to report.
- PostgreSQL/pgvector storage is not implemented and therefore not tested.
- Only Python 3.9.6 on macOS arm64 was exercised; other interpreters and platforms were not run.
- The GitHub Actions workflow was written but never executed.
- Compatibility with instrument-master-service's real v1 contract was not tested; only this project's own consumer fixture was.
- Retrieval was measured on nine synthetic queries; the figures say nothing about retrieval quality on real filings.
