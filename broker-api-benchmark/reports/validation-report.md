# Validation report

Tool: brokerbench 0.1.0 (go1.27.4, darwin/arm64). Broker documentation last checked: 2026-11-28.

**Live broker tests: not_performed.** No request was sent to any broker. Every check ran against the synthetic mock. Live behaviour of all four brokers is unverified.

| Check | Environment | Status | Requirement |
| --- | --- | --- | --- |
| `delay-100ms-detected` | simulated | pass | A synthetic 100 ms delay is detected within tolerance. |
| `throttle-within-budget` | simulated | pass | Throttling never exceeds the configured limits. |
| `missing-timestamp-not-fabricated` | simulated | pass | A missing source timestamp is not fabricated. |
| `rate-limit-and-auth-classified-separately` | simulated | pass | HTTP 429 and authentication errors are classified separately. |
| `equivalent-endpoints-and-sample-sizes` | simulated | pass | The report compares equivalent endpoints and records sample sizes. |
| `stream-recovery-measured` | simulated | pass | Controlled websocket reconnects and failure recovery are measured. |
| `rerun-is-byte-identical` | simulated | pass | A simulated run is deterministic: a rerun yields identical bytes. |
| `stored-summary-is-redacted` | simulated | pass | Stored summaries contain no credential, header or response body. |
| `invalid-inputs-rejected` | static | pass | Invalid, stale, missing and unsupported inputs are rejected with stable error codes. |
| `live-access-fails-closed` | static | pass | Live access and writes are refused unless every gate is open. |
| `loopback-delay-100ms-within-tolerance` | loopback | pass | Over real TLS sockets on 127.0.0.1 a 100 ms delay is detected within tolerance and connection phases are measured. |

## `delay-100ms-detected`: pass

- injected: 100ms added to every groww REST response; tolerance 1ms
- rest-full/dhan rtt p50: baseline 29.9 ms, candidate 29.9 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/dhan rtt p95: baseline 34.7 ms, candidate 34.7 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/dhan rtt p99: baseline 151 ms, candidate 151 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/groww rtt p50: baseline 40.0 ms, candidate 140 ms, delta 100 ms (n=520 and 520), verdict increase
- rest-full/groww rtt p95: baseline 44.7 ms, candidate 145 ms, delta 100 ms (n=520 and 520), verdict increase
- rest-full/groww rtt p99: baseline 157 ms, candidate 257 ms, delta 100 ms (n=520 and 520), verdict no_significant_change
- rest-full/upstox rtt p50: baseline 50.1 ms, candidate 50.1 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/upstox rtt p95: baseline 54.7 ms, candidate 54.7 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/upstox rtt p99: baseline 169 ms, candidate 169 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/zerodha rtt p50: baseline 60.0 ms, candidate 60.0 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/zerodha rtt p95: baseline 64.7 ms, candidate 64.7 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-full/zerodha rtt p99: baseline 179 ms, candidate 179 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/dhan rtt p50: baseline 42.8 ms, candidate 42.8 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/dhan rtt p95: baseline 47.7 ms, candidate 47.7 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/dhan rtt p99: baseline 163 ms, candidate 163 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/groww rtt p50: baseline 53.3 ms, candidate 153 ms, delta 100 ms (n=520 and 520), verdict increase
- rest-ltp/groww rtt p95: baseline 57.7 ms, candidate 158 ms, delta 100 ms (n=520 and 520), verdict increase
- rest-ltp/groww rtt p99: baseline 172 ms, candidate 272 ms, delta 100 ms (n=520 and 520), verdict no_significant_change
- rest-ltp/upstox rtt p50: baseline 62.8 ms, candidate 62.8 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/upstox rtt p95: baseline 67.7 ms, candidate 67.7 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/upstox rtt p99: baseline 181 ms, candidate 181 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/zerodha rtt p50: baseline 73.2 ms, candidate 73.2 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/zerodha rtt p95: baseline 77.7 ms, candidate 77.7 ms, delta 0 ns (n=520 and 520), verdict no_significant_change
- rest-ltp/zerodha rtt p99: baseline 194 ms, candidate 194 ms, delta 0 ns (n=520 and 520), verdict no_significant_change

## `throttle-within-budget`: pass

- run baseline: 4240 REST requests granted by the client and 4240 received by the mocks, 4 stream connection attempts, 0 budget violations
- run delay-100ms: 4240 REST requests granted by the client and 4240 received by the mocks, 4 stream connection attempts, 0 budget violations
- run faults: 427 REST requests granted by the client and 427 received by the mocks, 4 stream connection attempts, 0 budget violations
- run missing-timestamps: 496 REST requests granted by the client and 496 received by the mocks, 4 stream connection attempts, 0 budget violations
- run ws-reconnect: 496 REST requests granted by the client and 496 received by the mocks, 25 stream connection attempts, 0 budget violations
- baseline dhan/quote: documented 1 per 1s, enforced 1 per 2s, peak 1 in the enforced window
- baseline dhan/stream_connect: documented 1 per 1s, enforced 1 per 2s, peak 1 in the enforced window
- baseline groww/live_data: documented 10 per 1s, enforced 10 per 2s, peak 1 in the enforced window
- baseline groww/live_data: documented 300 per 1m0s, enforced 300 per 2m0s, peak 49 in the enforced window
- baseline groww/stream_connect: documented 1 per 1s, enforced 1 per 2s, peak 1 in the enforced window
- baseline upstox/market_quote_full: documented 50 per 1s, enforced 50 per 2s, peak 1 in the enforced window
- baseline upstox/market_quote_full: documented 500 per 1m0s, enforced 500 per 2m0s, peak 25 in the enforced window
- baseline upstox/market_quote_full: documented 2000 per 30m0s, enforced 2000 per 1h0m0s, peak 530 in the enforced window
- baseline upstox/market_quote_ltp: documented 50 per 1s, enforced 50 per 2s, peak 1 in the enforced window
- baseline upstox/market_quote_ltp: documented 500 per 1m0s, enforced 500 per 2m0s, peak 25 in the enforced window
- baseline upstox/market_quote_ltp: documented 2000 per 30m0s, enforced 2000 per 1h0m0s, peak 530 in the enforced window
- baseline upstox/stream_connect: documented 1 per 1s, enforced 1 per 2s, peak 1 in the enforced window
- baseline zerodha/quote: documented 1 per 1s, enforced 1 per 2s, peak 1 in the enforced window
- baseline zerodha/stream_connect: documented 1 per 1s, enforced 1 per 2s, peak 1 in the enforced window
- plan at 1 request per second per broker: rejected with RATE_BUDGET_EXCEEDED

## `missing-timestamp-not-fabricated`: pass

- rest-full/dhan: scripted: all missing; present 0, missing 120, invalid 0; quote_age n=0, p50 n/a (unknown); rtt n=120
- ws-ticks/dhan: 1200 ticks, 0 without a source timestamp; tick_age n=1200, p50 15.0 ms
- rest-full/groww: scripted: every fourth missing; present 90, missing 30, invalid 0; quote_age n=90, p50 290 ms; rtt n=120
- ws-ticks/groww: 1200 ticks, 0 without a source timestamp; tick_age n=1200, p50 20.1 ms
- rest-full/upstox: scripted: invalid for two minutes; present 96, missing 0, invalid 24; quote_age n=96, p50 301 ms; rtt n=120
- ws-ticks/upstox: 1200 ticks, 1200 without a source timestamp; tick_age n=0, p50 n/a (unknown)
- rest-full/zerodha: scripted: all present; present 120, missing 0, invalid 0; quote_age n=120, p50 1.16 s; rtt n=120
- ws-ticks/zerodha: 1200 ticks, 0 without a source timestamp; tick_age n=1200, p50 30.0 ms

## `rate-limit-and-auth-classified-separately`: pass

- upstox (HTTP 429 scripted): statuses map[ok:110 rate_limited:2]; 8 slots skipped during backoff; not halted
- groww (HTTP 401 scripted): statuses map[auth_error:3 ok:56]; halted: halted after 3 consecutive auth_error responses; 61 slots not sent after the halt
- dhan (HTTP 500 scripted): statuses map[ok:114 server_error:6]
- zerodha (hang and malformed bodies scripted): statuses map[malformed_response:3 ok:116 timeout:1]; 0 slots skipped as overrun

## `equivalent-endpoints-and-sample-sizes`: pass

- rest-full/dhan: POST /v2/marketfeed/quote; n=520 of 520 slots; p50 29.9 ms, p95 34.7 ms, p99 151 ms; error rate 0/520
- rest-full/groww: GET /v1/live-data/quote; n=520 of 520 slots; p50 40.0 ms, p95 44.7 ms, p99 157 ms; error rate 0/520
- rest-full/upstox: GET /v2/market-quote/quotes; n=520 of 520 slots; p50 50.1 ms, p95 54.7 ms, p99 169 ms; error rate 0/520
- rest-full/zerodha: GET /quote; n=520 of 520 slots; p50 60.0 ms, p95 64.7 ms, p99 179 ms; error rate 0/520
- rest-full comparisons: 6 paired rtt comparisons on 520 pairs each; quote age compared for 0 pairs and refused for 6 (different kind or resolution of source timestamp)
- rest-ltp/dhan: POST /v2/marketfeed/ltp; n=520 of 520 slots; p50 42.8 ms, p95 47.7 ms, p99 163 ms; error rate 0/520
- rest-ltp/groww: GET /v1/live-data/ltp; n=520 of 520 slots; p50 53.3 ms, p95 57.7 ms, p99 172 ms; error rate 0/520
- rest-ltp/upstox: GET /v2/market-quote/ltp; n=520 of 520 slots; p50 62.8 ms, p95 67.7 ms, p99 181 ms; error rate 0/520
- rest-ltp/zerodha: GET /quote/ltp; n=520 of 520 slots; p50 73.2 ms, p95 77.7 ms, p99 194 ms; error rate 0/520
- rest-ltp comparisons: 6 paired rtt comparisons on 520 pairs each; quote age compared for 0 pairs and refused for 6 (different kind or resolution of source timestamp)

## `stream-recovery-measured`: pass

- dhan outage 1: closed, 1 reconnect attempt(s), recovered in 513 ms, blackout 998 ms
- dhan outage 2: closed, 1 reconnect attempt(s), recovered in 517 ms, blackout 1.00 s
- groww outage 1: stalled, 6 reconnect attempt(s), recovered in 17.5 s, blackout 20.5 s
- upstox outage 1: closed, 4 reconnect attempt(s), recovered in 6.53 s, blackout 7.00 s
- zerodha outage 1: closed, 9 reconnect attempts, recovery unknown (window ended first)
- reconnects dhan: 3 connection attempts, never more than 1 per 1s
- reconnects groww: 7 connection attempts, never more than 1 per 1s
- reconnects upstox: 5 connection attempts, never more than 1 per 1s
- reconnects zerodha: 10 connection attempts, never more than 1 per 1s

## `rerun-is-byte-identical`: pass

- summary.json: 123155 bytes, sha256 1c0a168fdb64e7110a00c181f5ccdcd51a1bfe19d962d0389231fa5ac48f4330, identical across two runs
- metrics.prom: 28333 bytes, sha256 ed8182ccae1cef9f651b981dccc8d2067128d62584e69dd37d3631d58cbea213, identical across two runs

## `stored-summary-is-redacted`: pass

- summary.json: 83622 bytes; no credential value, request header or response field found (12 markers)
- report.md: 18052 bytes; no credential value, request header or response field found (12 markers)
- metrics.prom: 21191 bytes; no credential value, request header or response field found (12 markers)
- storing a file that contains a forbidden value: rejected with INTERNAL
- storing over an existing run: rejected with RUN_EXISTS

## `invalid-inputs-rejected`: pass

- unknown configuration schema version: rejected with UNSUPPORTED_SCHEMA_VERSION
- unknown plan schema version: rejected with UNSUPPORTED_SCHEMA_VERSION
- malformed run identifier: rejected with INVALID_INPUT
- unknown broker: rejected with INVALID_INPUT
- zero-length window: rejected with INVALID_INPUT
- stagger wider than the slot: rejected with INVALID_INPUT
- instrument record that expired before the run: rejected with STALE_INPUT
- auth session that expires before the run ends: rejected with STALE_INPUT
- instrument without identifiers for a broker: rejected with MISSING_CAPABILITY
- scenario file that cannot be read: rejected with SOURCE_UNAVAILABLE
- auth session without the market-data scope: rejected with PERMISSION_DENIED
- auth session source that cannot be read: rejected with SOURCE_UNAVAILABLE
- paper mode: rejected with UNSUPPORTED_CAPABILITY
- unmodified baseline: accepted

## `live-access-fails-closed`: pass

- live configuration while TRADING_MODE is unset: rejected with PERMISSION_DENIED
- fixture configuration while TRADING_MODE=live_read_only: rejected with PERMISSION_DENIED
- live run against an unverified broker (dhan): rejected with UNVERIFIED_CAPABILITY
- live websocket plan: rejected with UNSUPPORTED_CAPABILITY
- live plan larger than its request cap: rejected with RATE_BUDGET_EXCEEDED
- live environment without the consent statement: rejected with PERMISSION_DENIED
- live environment with consent but no credentials: rejected with PERMISSION_DENIED
- POST https://api.kite.trade/orders/regular: rejected with WRITE_BLOCKED
- DELETE https://api.kite.trade/orders/regular/1: rejected with WRITE_BLOCKED
- POST https://api.kite.trade/quote: rejected with WRITE_BLOCKED
- GET https://api.kite.trade/user/margins: rejected with WRITE_BLOCKED
- GET https://example.invalid/quote: rejected with HOST_NOT_ALLOWED
- GET http://api.kite.trade/quote: rejected with HOST_NOT_ALLOWED
- requests that reached the transport: 0

## `loopback-delay-100ms-within-tolerance`: pass

- injected: 100ms added to every groww REST response; tolerance 25ms; real TLS sockets on 127.0.0.1
- rest-full/groww rtt p50: baseline 41.0 ms, candidate 141 ms, delta 100 ms (n=20 and 20), verdict increase
- rest-full/upstox rtt p50: baseline 50.2 ms, candidate 50.0 ms, delta -164 µs (n=20 and 20), verdict no_significant_change
- run loopback-baseline: 96 REST requests granted by the client and 96 received by the mocks, 2 stream connection attempts, 0 budget violations
- run loopback-delay-100ms: 96 REST requests granted by the client and 96 received by the mocks, 2 stream connection attempts, 0 budget violations
- phases groww: reused connection: ttfb p50 141 ms of rtt p50 141 ms, connect and tls n/a; fresh connections (n=20): connect p50 231 µs, tls p50 2.90 ms, rtt p50 145 ms; dns n/a (IP literal)
- stream groww: 20 ticks over a real websocket, tick age p50 20.9 ms
- phases upstox: reused connection: ttfb p50 50.0 ms of rtt p50 50.0 ms, connect and tls n/a; fresh connections (n=20): connect p50 216 µs, tls p50 2.92 ms, rtt p50 51.2 ms; dns n/a (IP literal)
- stream upstox: 20 ticks over a real websocket, tick age p50 25.3 ms

