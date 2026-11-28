# Registry architecture and v1 contracts

## Snapshot boundary

The only writer is the local CLI. A v1 manifest declares fixture mode, an effective exchange day and exactly one source per supported broker. Each source declares a version, filename, UTC-normalizable observation timestamp and SHA-256 over its exact bytes. A source must be a regular file beneath the manifest directory, with a basename and a maximum size of 8 MiB. Each observed instant must fall on the effective exchange day and precede or equal ingestion. The parser rejects empty feeds, malformed records, invalid units and inconsistent identity evidence before publication. CSV columns are matched by name. Additive provider columns are allowed.

The revision is SHA-256 over the normalized manifest serialized by the Go v1 encoder, with sources sorted by broker and timestamps normalized to UTC. The file digests bind the revision to the source data. Ingestion time is recorded separately. Reordering the manifest's sources or rerunning the same revision preserves its identity. Content changes require a new source version and a later effective date. Operators control the manifest and the input directory. Checksums detect corruption and bind a diff to the reviewed bytes.

## Listing identity and contract units

The ID identifies a venue listing. Its components are colon-separated and start with `im1`.

- Cash keys use exchange, `CASH`, series and either `isin-<ISIN>` or `sym-<symbol>`. Supplied ISINs pass syntax and check-digit validation. A same-day venue/series/symbol match can supply a missing ISIN when exactly one candidate exists. Symbol-only listings have limited continuity across renames. An ISIN change yields a new identity.
- A corporate rename with the same venue, series and ISIN keeps the listing ID. Effective-dated snapshots preserve both spellings and contract specifications.
- Futures use exchange, `FUT`, series, `sym-<underlying>` and expiry. Options use `OPT` and append the normalized strike and right. Listed contracts in the fixture use the `INDEX` series. The two derivative adapters normalize their provider trading symbols to the underlying for canonical lookup.
- Lot is a positive signed 64-bit integer in instrument units. Ticks and strikes are positive, exact decimal strings in INR. Input price precision is limited to 12 integer and 8 fractional digits before unit conversion. The Upstox fixture supplies ticks in paise. Zero-filled provider strike fields on cash and futures represent an inapplicable strike. Missing tick or lot invalidates the snapshot.

Within a snapshot a broker token maps to one listing, and a broker has one token per listing. Different sources must agree on the listing's normalized attributes. Conflicts reject the whole proposed revision. A query without enough qualifiers returns sorted candidates under `result.candidates` with `AMBIGUOUS_LOOKUP`.

## Effective time

A query chooses the last accepted snapshot effective on or before its requested date. It returns the listing and specification visible on that date. The clock for omitted dates is UTC+05:30. Before the first snapshot, lookups return `NOT_FOUND`. After the last snapshot, cash listings carry forward and expose their actual source dates. A contract expires after its stated calendar day, even between refreshes.

Mapping validity is the maximal contiguous run of snapshots with the same broker, token and canonical ID. Its interval starts at the first effective day and ends at the earlier of disappearance, reassignment or the day following expiry. An unchanged mapping can span a specification update. Disappearance and reappearance create distinct intervals. Queries use current knowledge of effective history. Observation and ingestion timestamps are provenance, and v1 has no separate knowledge-time query axis.

## Publication and persistence

Review compares the proposed full snapshot with its immediate accepted predecessor. Changes are sorted by broker and token and include both sides of a reassignment or attribute change. The review ID hashes the baseline and candidate revisions. Applying a reviewed ID against a changed baseline fails. An already committed revision is idempotent, including after later refreshes.

The file journal writes and syncs a temporary file, hard-links it to the next immutable sequence number, and syncs the directory. The PostgreSQL backend inserts the same checksummed payload into `im_fixture_journal_v1` with the expected sequence as its primary key. Concurrent writers that lose the insert/link race reread history and revalidate the baseline. Readers verify envelope checksums and contiguous sequence numbers. A failed or partial read produces an error. Each HTTP lookup reloads the journal and sees the latest committed data without restarting the service.

The fixture volume suits full-snapshot storage. PostgreSQL uses the operator's `psql` client and libpq service settings. Query latency includes one client startup and journal read. The in-memory benchmark times only resolution after loading. Indexed historical tables would be a separate scaling change.
