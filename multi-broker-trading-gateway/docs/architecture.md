# Architecture and API

The executable owns one mode for its lifetime. The embedded v1 fixture catalog supplies an opaque account grant, a maximum quantity, effective dates, exchange-specific ticks and lots, and four provider token namespaces. A sandbox catalog comes from the operator. The account, product, size, side, time window and capability gates run before any broker dispatch. Monetary fields use int64 paise. The Upstox adapter renders JSON decimal INR directly from the integer.

## Journal and reducer

An order ID is derived from mode, opaque account and the original client ID. Each place, modify or cancel needs a distinct client ID within the mode. Matching retries return the stored command result. Reusing a key with different parameters returns a conflict. Read the order resource for current state after later commands.

1. Append and sync an intent event with state `UNKNOWN`. Its event cursor is a gateway-local integer.
2. Dispatch the validated command once. The offline broker writes a separate private receipt. A dropped response leaves the public projection at `UNKNOWN`.
3. Append a definite acknowledgement or rejection. An ambiguous response, malformed success, storage failure after dispatch or timeout preserves uncertainty. A rejected modification retains the preceding accepted terms.
4. A read-only reconciliation compares the matching receipt with the outstanding command. A receipt for an earlier modification cannot resolve a later one. Terminal states are absorbing. The reducer checks identity, timestamp, cumulative fills and allowed state progression. Identical observations produce no event.
5. Replay rebuilds orders, idempotency keys and receipts without calling an adapter. A crash before dispatch can leave an intent with no receipt. The only supported outcome in that case is continued uncertainty.

The local append-only JSONL journal uses an exclusive file lock, newline framing and fsync. Replay trims only an unterminated tail and rejects malformed committed records. PostgreSQL stores JSONB records under a unique mode/sequence key using a pinned connection and a session advisory lock. A storage failure disables subsequent writes until restart. Order commands run serially within one gateway. The server admits up to 64 active handlers including up to 32 WebSocket streams. History is indexed in memory for the lifetime of this local MVP.

## REST and stream

All POST requests require `X-Gateway-Version: 1`. JSON commands use `version: 1`. Payloads are limited to 16 KiB. Order prices are positive integer paise and quantities are integer shares. Both the file and API reject incompatible schemas.

| Method and route | Input and result |
| --- | --- |
| GET /v1/capabilities | Dated matrix of simulated, remote, sandbox and unsupported operations for the current mode. |
| GET /v1/brokers/{broker}/profile | Redacted profile with observed time, source and nullable cash flag. An absent provider field produces null. |
| POST /v1/orders | Submit the example intent. Returns an event or a coded error. |
| GET /v1/orders/{id} | Latest order projection. Missing fill quantity is null. |
| POST /v1/orders/{id}/modify | Version, fresh client_id, quantity and price_paise. |
| POST /v1/orders/{id}/cancel | Version and fresh client_id. Sandbox acknowledgement is CANCEL_REQUESTED. |
| POST /v1/orders/{id}/reconcile | No body. Reads broker evidence for this order. |
| POST /v1/fixture/reports | Fixture/paper only. Fields are version, order_id, broker_order_id, state, filled_quantity and observed_at. |
| GET /v1/events?after=N | Up to 64 public events strictly after N. Use the final cursor for the next page. |
| GET /v1/stream?after=N | WebSocket upgrade. Replays then follows the same persistent cursor with bounded writes. |
| GET /health | Journal health, unresolved orders, ignored updates, provider attempts, catalog coverage and freshness, HTTP result counts and cumulative processing time. |

Event envelopes preserve mode, source, effective date and UTC ingestion time. The order projection carries the most recent broker observation time when available. The initial UNKNOWN event has no broker observation. A private synthetic receipt never appears on the public event stream. The fixture exercise uses 27 November 2026 in IST. Actual server intake and broker response observations use the running clock.

## Errors and operations

Invalid input returns 400, missing resources 404, permissions 403, unsupported capabilities 422, stale rules or key conflicts 409, rate limiting 429, and unavailable sources or open circuits 503. An ambiguous write returns 202 with `UNKNOWN_OUTCOME` and its durable order ID. Request logs contain a random correlation ID, operation, duration and outcome; raw payloads and credentials stay out of logs.

Safe remote reads allow two attempts on transient unavailability, one second apart. Writes have one attempt. Each broker transport admits at most one request per second within the process. A 429 pauses that transport for 30 minutes. Three consecutive source failures open its circuit for 30 seconds. The underlying HTTP deadline is five seconds, redirects are disabled, and the final transport verifies HTTPS host, path, query and method. The service only listens on loopback.
