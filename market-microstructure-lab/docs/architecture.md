# Contracts and calculations

The public service entry is `microstructure.analysis.analyze(document, mode="fixture", required=None)`. The CLI reads one UTF-8 JSON file, calls the same service, then writes a report. The service validates each input even when called in-process. It keeps no state between jobs.

## Version 1 envelope

The exact envelope keys are `schema_version` (value `microstructure.v1`), `window` and `snapshots`. New producers can emit this contract at the aggregator or replay boundary. The schema version applies to every nested record, including features and quality flags. [Complete working example](../fixtures/hand-book.v1.json)

- **ObservationWindow** defines one source, venue, cash instrument, execution mode and effective date. Supply a unique window ID per source/instrument/configuration. Both ends of the half-open receive interval must fall on one Asia/Kolkata date, allowing an exclusive end at midnight. Persist UTC epoch microseconds. Tick size is integer paise per price increment. Max depth ranges from zero to 20. Requested imbalance depth ranges from one to 20. A request can exceed the feed’s configured depth and yield missing values. Declare whether the feed supplies share quantities and whether snapshots represent events or samples.
- **DepthSnapshot** carries a unique capture ID, local receive time, optional source time, optional stream sequence, supplied session and both sides of a full snapshot. A missing side uses null or an empty list. Each level carries a positive price on the configured tick and an optional nonnegative integer share quantity. Both side keys and both level keys are required. Bids strictly descend and asks strictly ascend. Snapshots replace all levels. There is no carry-forward from earlier rows.
- **MicrostructureFeature** links to its snapshot through the ID `window-id/snapshot-id`. The report’s window supplies the shared provenance and effective date. Spread uses integer paise. Midpoint uses thousandths of INR, calculated as five times the sum of the best prices in paise. Each side’s total uses the first K levels only. Imbalance is one million times the difference divided by the sum, rounded half-even to an integer. Zero observed shares are valid. A zero denominator makes imbalance undefined.
- **QualityFlag** uses stable string codes on individual features. Summary counts include all flags, so counts can overlap. Static capabilities describe the declared feed. Row-level coverage reflects what was actually observed. Requesting an unavailable capability returns `MISSING_CAPABILITY`. Queue position is always unavailable.

## Time and filtering

Walk the array in capture order, even when clocks regress. Compare adjacent eligible snapshots. A filtered row breaks the comparison chain. A null source timestamp or sequence prevents that pair’s corresponding comparison. A forward sequence jump on an event feed signals a discontinuity. A long arrival gap signals silence of unknown cause. A sampled feed can intentionally skip sequence numbers. No synthetic sequence is assigned to imported records.

Only continuous observations inside `[start_us, end_us)` enter window statistics. Auction, closed and out-of-window rows remain in the feature output with null measurements. For eligible rows, stale means receive minus source time exceeds `stale_us`. Clock-ahead and regressing observations retain their signed diagnostic values. Stale and crossed observations suppress book features. A locked book has a valid zero spread. All eligible arrivals, including stale, crossed and incomplete quotes, count toward the observed rate. Reports use the full configured wall-time denominator. They cannot measure active trading duration during unknown interruptions.

Means are equally weighted by available snapshot values. Summary values use exact integer inputs and decimal rounding to six places. Empty populations have null min, max and mean. A valid window with zero received records has zero observed arrivals and unknown coverage. A missing file is an error.

## Replay and failure boundaries

Replay is bounded to 100,000 snapshots, 20 levels per side and a 64 MiB local input. Runtime is proportional to the number of supplied levels plus the number of output rows. Input and output are materialized in memory. Per-job stderr logging includes a random correlation ID, status, duration and diagnostic counts. Result files keep job telemetry separate so deterministic output compares byte-for-byte. Repeated runs replace one complete report atomically. Concurrent writers to the same destination leave the last completed report. There are no order operations, background queues, network adapters or credentials.

The prerequisite projects currently describe a MarketEvent and RecordedEvent in their plans. A future adapter must preserve their receive order and optional source fields and supply complete snapshot boundaries and declared capabilities. Their wire compatibility has not been established.

## Synthetic event-time experiment

The complete synthetic control has one observation every 10 ms of source time. For each nonzero imbalance, multiply the future midpoint change by the direction of the current imbalance. Average those signed changes separately at exact 10, 50 and 250 ms horizons and report the contributing pair counts. Missing endpoints, including the right edge of the observation window, contribute no pair. The generator's source times are unique. This forward-looking descriptive statistic is computed only on the complete synthetic window.
