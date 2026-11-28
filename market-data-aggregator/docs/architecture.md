# Architecture

A single Go process embeds the versioned replay configuration, gateway grants, instrument mappings and generated frames. One event loop owns the sessions, FIFO and snapshots. The scripted receive clock and explicit consumer drain points make reconnect races and bursts reproducible. The CLI accepts only the embedded fixture as its input.

## Session and decoder boundaries

The controller resolves an opaque reference against the fixture gateway's issued handles. It verifies broker, consumer, scope, mode, creation, expiry and revocation at open and before decoding. It deduplicates the requested subscriptions by stable ID, validates the product and quota, and sends one batch per successful connection generation. An older generation cannot revive a disconnected feed. Each attempt opens a new mock transport and gets a one-second deadline. Only source unavailability is retried, up to three attempts. A failed subscription closes its connection before another attempt.

The feed package decodes the selected message type and returns a batch of source quotes. Binary frames are capped at 64 KiB. Kite frames can contain several packets. Groww SDK maps and Upstox protobuf maps are traversed in stable provider-key order. Unknown Upstox protobuf fields with supported wire types can be skipped. Other subscription products return an explicit capability error. All quotes in a frame must pass subscription and mapping checks before enqueueing starts.

## Contracts

- **MarketEvent** uses `mda.market_event/v1`. The instrument is an exchange-qualified cash listing. Source keys and the mapping's effective date provide lineage. All consumer prices use integer INR paise and depth quantities use shares. The event ID is the first 128 bits of the SHA-256 hash of its serialized v1 content with an empty ID field. Replaying the same delivery yields the same ID.
- **Subscription** uses `mda.subscription/v1`. Its ID hashes the versioned identity domain, source, provider key and product. The fixture supports one distinct subscription on one connection per source.
- **FeedGap** uses `mda.feed_gap/v1`. A dropped normalized event identifies the instrument. A disconnect records the source and replay time. The counters record observed loss or interruption. The four selected products supply no sequence range.
- **Time** is stored in UTC. Mapping dates use Asia/Kolkata and half-open validity intervals. Ordering uses the exchange timestamp when supplied, then provider timestamp, last trade timestamp or receive time. The receive and ingestion clocks coincide in the synchronous fixture. Receive time and content ID break ordering ties.
- **Depth** is null when the product omits its book. A supplied Kite book can have empty sides. Only non-padding, positive price/quantity levels are retained. An empty side has a null best price.

## Quality monitor and private consumer

The FIFO drops the arriving event when full. The monitor increments the source counter and records a gap. Draining publishes newer events to the consumer and updates the corresponding source/listing snapshot after successful delivery. A late event increments the out-of-order count. If the consumer fails, the error propagates and the unacknowledged queue suffix remains available for retry within that runner. A restarted downstream consumer can deduplicate replayed events by ID.

At each replay step, receive-time retention removes expired queued events, snapshots and diagnostics. Up to 32 gaps and 32 redacted rejections are retained. Counters last for the job. Freshness reports both receipt age and observation age. The sample flags age over two seconds as stale and future observation times as clock skew. Missing source clocks produce a null observation age. Historical errors, drops, late arrivals, missing coverage and stale snapshots can each degrade the job result.

The default sink stores state in process memory. The stream command writes NDJSON to its caller. The report command atomically replaces a private file after serializing a complete run. Each CLI invocation starts its own replay and has a 30-second deadline.
