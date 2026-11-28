# Architecture and contracts

## Sources and time

The v1 registry selects a source ID, local feed format, display name, priority and freshness threshold. Each source requires explicit synthetic rights and fixture-read capability. The registry bounds the input to 100 files of at most 2 MB each. The adapters read local RSS 2.0 or JSON API envelopes. The RSS extension carries observation history, event times and evidence labels. Unknown formats, non-fixture modes, invalid schemas and source mismatches fail closed.

Every event has an effective time, publication time, observation time and ingestion time. Publication must precede or equal observation, which must precede or equal ingestion. The visible instant is the latest of ingestion, effective time and any embargo. The archive uses fixed-width UTC instants. The CLI accepts explicit offsets and presents dates in Asia/Kolkata.

The edition window is open at its start and closed at the cutoff. A story belongs to the first 24-hour edition in which it became visible when running consecutive daily cutoffs. A late observation therefore appears in the next scheduled edition. Arbitrary manual cutoffs may overlap. An announced future calendar date belongs to a visible fact. The eventual release is a separate event with its own visibility gate.

## Claims and coverage

1. Validate each MarketEvent and its research Evidence v1 passage. Verify SHA-256 against the provided UTF-8 document and compare the exact character span. A single-passage fixture uses the quote as its entire document. A longer document supplies `document_text`. Financial amounts and units retain the source's exact decimal spelling in the quote.
2. Retrieve visible events from an indexed SQLite snapshot. Group copies by the immutable origin story identifier and editorial kind. An unkeyed copy must have the same effective instant and match the quote after case folding and whitespace normalization. Prefer the highest-priority source, then earlier publication and event ID. Keep every visible citation. Distinct revisions that merit a new headline require a new origin story identifier.
3. Match one explicit category tag at confidence 0.95, or the uniquely strongest keyword category at 0.75. Ambiguous or unmatched evidence has category `unknown` and null confidence. These are rule weights. The source envelope supplies the editorial kind. A rumor's sector classification affects its topic alone.
4. Emit the most recent twelve eligible stories by first visibility, with a stable story ID tie-break. Report any overflow. Each DigestClaim carries a verbatim headline, topic, weight, kind and dated citations. CalendarEntry references the supporting claim. Watchlists match any associated instrument before truncation.
5. CoverageReport considers the last poll at or before the cutoff for every registered source. A successful empty poll is healthy until its freshness threshold elapses. Missing polls and reported outages yield `source_unavailable`. An old successful poll yields `stale_input`. Coverage is independent of watchlist membership.

## Publication and replay

The snapshot identity hashes normalized events, poll history, registry metadata and missing sources. Each edition key hashes the contract version, mode, exact UTC cutoff, registry identity and sorted watchlist. The scheduled cutoff yields one key per IST date and watchlist. A committed edition pins its snapshot, including partial coverage.

One SQLite write transaction covers snapshot insertion, edition creation and the job outcome. Concurrent runs serialize at the database boundary and a repeated key reads the saved edition. An invalid record rolls back the transaction and records a redacted failure. An explicit archived replay checks the registry identity and rejects a different snapshot for an already published key. File changes between runs form distinct snapshots for unpublished editions. Each feed directory represents a complete fixture dataset.

The storage schema and public record types carry version 1. Stable IDs derive from canonical JSON with SHA-256. The CLI emits JSON job records to stderr and edition content to stdout. Status exposes job counts by outcome, edition count, last job and duration. Per-edition metrics include duplicates, omitted stories, source counts, poll ages and warnings.
