# Architecture and contracts

The OMS has one Go process, one SQL store, and a local React operator console. The API accepts version 1 JSON and rejects unsupported fields, fractional units and invalid timestamps. A fixture adapter maps delivery orders to their broker token and product code. Each placement pins the relevant catalog observation, lot, tick, quantity limit and effective day for historical replay.

## Transaction boundaries

1. A command specifies a stable request ID, order ID, action and expected aggregate version. Placement starts at version zero. Matching redeliveries return the current view. Reuse of the same ID with a different payload returns `CONFLICT`.
2. One transaction writes the command receipt, contiguous per-order journal entry, updated view and queued outbox row. One small database-wide writer lock serializes these operations across processes and bounds the outstanding queue at 1,024. Readers can operate independently. This is a deliberate throughput constraint for this fixture workload.
3. The worker commits a claim before delivering a queued command. A stopped process can leave a claimed row. Only queued rows are eligible for dispatch. Claimed, awaiting and uncertain writes appear in the operator queue until evidence resolves them.
4. Each accepted broker snapshot, including a fill, updates the journal, view, execution identity and relevant outbox row in a transaction. Full cumulative snapshots can span source sequence gaps. A new snapshot must advance the broker sequence. Source sequence and journal revision are independent.
5. Replay folds the journal in per-order sequence, checks each recorded status and cumulative quantity, and compares the complete views. Server startup and manual rebuild replace the projections atomically. A persisted order revision ahead of the available journal stops recovery and preserves the existing evidence. Command receipts, execution identities and delivery claims survive rebuild.

## State and evidence

`PENDING` records local placement. `OPEN`, `PARTIAL`, `COMPLETE`, `CANCELED` and `REJECTED` record broker evidence. `UNKNOWN` retains the last confirmed quantity and clears the current cumulative estimate. A broker order ID from a sandbox receipt only records acknowledgement and awaits subsequent evidence.

A cancel or amend request leaves the confirmed order terms and state in place until a correlated response or terminal snapshot arrives. Partial fills can advance while a change is pending. A full fill supersedes a pending cancel. A higher-sequence complete snapshot can confirm a late execution after cancellation. An amendment overtaken by fills is declined if its quantity falls below the executed total.

A new fill supplies a stable execution ID, quantity delta, price in integer paise and a cumulative snapshot. Its delta must agree with the previous confirmed cumulative quantity. An identical execution redelivered under a new event ID leaves the revision unchanged. Conflicting execution identities, regressing quantities and incompatible state transitions move the order to reconciliation and preserve the disputed evidence. A newer consistent snapshot can resolve it. Snapshot-only updates establish cumulative quantity and leave individual execution details unspecified.

## API

The server embeds all browser assets and binds to a numeric loopback address. Mutation endpoints require `application/json`. Requests have a five-second processing deadline and a 16 KiB body limit. The browser view polls every two seconds and displays local exchange time. Times in persisted payloads use UTC.

| Endpoint | Operation |
| --- | --- |
| `GET /api/v1/orders` | Current views, ordered by stable order ID |
| `GET /api/v1/orders/{id}/events` | Ordered audit trail including commands, receipts, evidence and projected status |
| `POST /api/v1/commands` | Place, amend or cancel at an expected version |
| `POST /api/v1/evidence` | Ingest a synthetic sequenced broker snapshot, optionally with a fill |
| `POST /api/v1/sandbox-receipts` | Ingest a wrapped synthetic Upstox v2 write acknowledgement |
| `POST /api/v1/baskets` | Admit up to 16 independently executable paper legs and return per-leg results |
| `GET /api/v1/baskets/{id}` | Retrieve durable leg-to-order associations and admission errors |
| `GET /api/v1/outbox` | Outstanding work and delivery state |
| `GET /api/v1/health` | Database liveness, mode, catalog observation and instrument coverage |
| `GET /api/v1/metrics` | Process-local outcome counts and processing microseconds, evidence coverage, outstanding work and open correctness issues |

The [place request](../examples/place.json) and [versioned lifecycle script](../fixtures/lifecycle.json) contain executable examples for the write contracts. Amend supplies a complete pair of replacement terms in `amend`. A cancel supplies only the common request fields. `expected_version` is the last observed order version. An explicit `amend_applied` on a correlated snapshot resolves a pending amendment.

Error responses contain a stable code and correlation ID. Invalid input returns 400, denied sources 403, missing orders 404, conflicting versions or stale evidence 409, unsupported capabilities 422, queue saturation 429, and unavailability 503. Valid higher-sequence evidence that exposes a business contradiction returns the updated `UNKNOWN` order for review.

## Paper basket coordination

A basket has a stable ID and ordered, uniquely named legs. Duplicate leg IDs invalidate the envelope. Individual instrument, tick or lot failures are recorded on the affected leg. In one local transaction, the coordinator persists the admission results and creates one journal and one outbox command per valid leg. A storage failure or saturated outbox rolls back the admission transaction. Order IDs are derived from basket and leg IDs. A repeated basket request cannot enqueue a second set of orders. Inspect each leg in the blotter to see its current execution state.

## Limits

Full blotter reads and replay currently load the fixture population in memory. The journal keeps the complete local history, including superseded decisions. The reconciliation workflow requires a synthetic authoritative snapshot. A timeout, restart or acknowledgement alone cannot establish the number of filled units.
