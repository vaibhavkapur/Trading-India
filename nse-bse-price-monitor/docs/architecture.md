# Architecture and contracts

The command reads a configuration and a JSON Lines stream from regular files. The replay package takes a configuration and an io.Reader, which keeps transport independent of matching. All calculations use the replay ingestion clock. Running the same files at a different wall time produces byte-identical JSON.

## Identity and contracts

- The configuration envelope is `monitor.config/v1`. Its ID, source, fixture mode and IST session date apply to its registry and inventory snapshot. Each pair explicitly lists venue-specific IDs, segment, series, ISIN and tick size. Configuration rejects repeated listings, duplicate ISIN pairs, invalid ISIN check digits, different ISINs and unsupported series combinations. Each match key carries ISIN, ordinary cash equity class, INR and share units.
- Each `monitor.venue_quote/v1` contains a unique quote ID, source, execution mode, venue, listing, ISIN, series and exchange/receive/ingest timestamps. Quotes use whole shares and integer paise. Null or omitted bid, ask or size makes the book unsuitable. Optional last-traded price is descriptive. Synthetic fixture files define this adapter contract independently of changes in the sibling services.
- The `monitor.cost/v1` schedule specifies the session date and both rates in integer basis points. A missing rate fails validation. Explicit zero is valid.
- The private `monitor.report/v1` carries the configuration, stats, diagnostics and `monitor.discrepancy/v1` events. Each event references both quotes, listings and time triples. Its SHA-256 ID covers the configuration digest and directional observation. The job ID covers the normalized configuration and exact feed bytes. Operational duration is emitted separately.

## Join and pricing

Index listings by venue and exact listing ID. Check each quote against the registered ISIN and series. Retain the latest snapshot and an exchange-time watermark per leg. A later invalid snapshot clears that leg. An older exchange-time update is diagnosed and discarded. Equal exchange times use file arrival order. Duplicate quote IDs and decreasing ingest times fail the job.

On each accepted arrival, calculate the age of both quotes at the incoming ingest time. Both must fall within max age and their exchange timestamps must fall within max skew. Checks use full timestamp precision and inclusive bounds. Reported durations truncate to whole milliseconds. Locks within a venue are accepted and crossed books are excluded.

For each aligned pair, evaluate both directions. Matched shares are the minimum of target, buy ask size and sell bid size. Gross is quantity times sell bid minus quantity times buy ask. Charge each leg its configured basis points on notional, rounding each fee up to the next paise. Subtract both fees for estimated net. Price, quantity and rate limits keep all intermediate products within signed 64-bit range.

Settlement is unverified in each event. Seller inventory is compared with matched size. Unknown or insufficient inventory also raises a short-sale flag. Inventory describes a static research assumption and is never consumed. A size-limited flag identifies a top-of-book cap.

## Aggregation and publication

Counts describe quote arrivals and directional observations. For each pair and direction a positive-net span runs from its first to its last consecutive positive sample. A failed join, invalidating update, nonpositive sample, or expiry of the prior books ends it. A singleton contributes zero milliseconds. This is an observed span with no extrapolation between the last sample and expiry. Size distributions include both directions of every aligned pair. The reported median uses the lower middle observation. Empty distributions are null.

At most 1,000 configured pairs, 10,000 input rows, 1 MiB of configuration and less than 64 KiB per JSON line are supported. Replay checks cancellation between rows. Reports are assembled in memory. File export writes a private temporary file in the destination directory and renames it after a successful close. Concurrent exports to one path publish complete files with last-writer-wins semantics.
