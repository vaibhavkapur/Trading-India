# Assumptions and what was actually checked

This file records what was verified, against which source and when, and what was assumed. The machine-readable form of the broker facts is `brokerbench capabilities` (`reports/capabilities.json`); each stored run carries its own assumptions (`brokerbench report --run DIR --format assumptions`).

## What was not done

Stated first because it bounds everything else.

- **No request was sent to any broker.** No credential was used, no account was involved, no market data was received. Every result in `reports/` comes from the synthetic mock.
- **Live read-only mode has never run.** Its refusal paths are tested; its success path has only ever met the mock.
- **The broker facts below come from reading public documentation pages on 2026-11-28**, not from observing the APIs. Request shapes, response parsing, error formats and rate limits may differ in practice.
- **Dhan's documentation could not be retrieved** (see below). Everything about Dhan is recalled, marked unverified and refused in live mode.
- **Account-level conditions were not checked for any broker:** API subscription or pricing, market-data entitlement, static-IP requirements, and terms on automated polling. The operator must check them before a live run.
- **The Prometheus and Grafana stack was never started.** No Docker daemon was available.
- **The prerequisite services were not integrated.** The Authentication Gateway and Instrument Master Service contracts are consumed as local fixture files in this project's own minimal schema, which has not been reconciled with those services' actual schemas.
- **The milestones were delivered together, not as five separately reviewed changes.** Each has its own tests and a reproducible demonstration, listed in `plan.md`.

## Documentation checks, 2026-11-28

### Zerodha Kite Connect: verified

| Fact | As implemented | Source |
| --- | --- | --- |
| Full quote | `GET https://api.kite.trade/quote?i=EXCHANGE:SYMBOL` | <https://kite.trade/docs/connect/v3/market-quotes/> |
| Last price | `GET /quote/ltp?i=EXCHANGE:SYMBOL`; response carries `instrument_token` and `last_price` only | same |
| Headers | `X-Kite-Version: 3`, `Authorization: token api_key:access_token` | <https://kite.trade/docs/connect/v3/> |
| Source timestamp | `timestamp` of the full quote, "the exchange timestamp of the quote packet", second resolution | market-quotes page |
| Rate limit | Quote: 1 request per second | <https://kite.trade/docs/connect/v3/exceptions/> |

Assumed: the documentation does not state the time zone of `timestamp`; **Asia/Kolkata is assumed.** If it were UTC, every Zerodha quote age would be off by 5 h 30 min, which would be obvious in a live report. Both quote endpoints are treated as one rate group.

### Upstox: verified, with one deprecation

| Fact | As implemented | Source |
| --- | --- | --- |
| Full quote | `GET https://api.upstox.com/v2/market-quote/quotes?instrument_key=...` | <https://upstox.com/developer/api-documentation/get-full-market-quote/> |
| Last price | `GET /v2/market-quote/ltp?instrument_key=...`; `last_price` and `instrument_token` only | <https://upstox.com/developer/api-documentation/ltp/> |
| Headers | `Authorization: Bearer <access_token>`, `Accept: application/json` | API documentation |
| Source timestamp | `timestamp` of the full quote, the time "at which the feeds was updated", RFC 3339 with milliseconds and offset | full-market-quote page |
| Rate limit | Standard APIs: 50 per second, 500 per minute, 2,000 per 30 minutes, applied per API | <https://upstox.com/developer/api-documentation/rate-limiting/> |

Notes: the v2 LTP endpoint is documented as **deprecated** in favour of LTP Quotes V3, whose reference page could not be retrieved, so v2 is what is implemented. Response keys (`NSE_EQ:SYMBOL`) differ from the requested `instrument_key` (`NSE_EQ|ISIN`); entries are matched on `instrument_token`. Because the limit is per API, the two endpoints are separate rate groups.

### Groww Trading API: verified

| Fact | As implemented | Source |
| --- | --- | --- |
| Full quote | `GET https://api.groww.in/v1/live-data/quote?exchange=&segment=&trading_symbol=` | <https://groww.in/trade-api/docs/curl/live-data> |
| Last price | `GET /v1/live-data/ltp?segment=&exchange_symbols=EXCHANGE_SYMBOL`; a map of symbol to price only | same |
| Headers | `Authorization: Bearer <access_token>`, `X-API-VERSION: 1.0`, `Accept: application/json` | <https://groww.in/trade-api/docs/curl> |
| Source timestamp | `last_trade_time` of the quote, epoch milliseconds. The quote has no quote-packet timestamp | live-data page |
| Rate limit | Live Data (quote, LTP, OHLC): 10 per second and 300 per minute, shared by the type | <https://groww.in/trade-api/docs/curl> |

### Dhan: unverified

The DhanHQ v2 documentation at <https://dhanhq.co/docs/v2/market-quote/> is a client-rendered site and could not be retrieved on 2026-11-28. The following is **recalled from earlier documentation and not checked**:

- `POST https://api.dhan.co/v2/marketfeed/ltp` and `POST /v2/marketfeed/quote`, with a JSON body mapping exchange segment to security IDs, and headers `access-token` and `client-id`. These are POST requests that read data; the guard allows exactly these two paths.
- The full quote carries `last_trade_time`, assumed to be a second-resolution Asia/Kolkata string.
- Quote APIs are limited to 1 request per second.

Consequences: Dhan endpoints carry `"status": "unverified"`, every report that includes Dhan carries `UNVERIFIED_ENDPOINT`, and a live run naming Dhan is refused with `UNVERIFIED_CAPABILITY`. Dhan remains in the fixtures so that the four-broker comparison logic is exercised.

### Streams: not implemented for any broker

Kite streams binary packets, Upstox Market Data Feed V3 is protobuf over an authorised URL, Dhan's feed is binary, and Groww's is consumed through its SDK. No decoder is written. `ws_ticks` exists only against the fixture feed, which speaks this project's own JSON protocol. No broker documents a reconnect rate; the 1-per-second reconnect budget is this project's conservative choice and applies to the fixture only.

## Timestamp semantics

| Broker | `quote_full` timestamp | Kind | Resolution | `quote_ltp` |
| --- | --- | --- | --- | --- |
| Zerodha | `timestamp` | quote time | 1 s | none |
| Upstox | `timestamp` | quote time | 1 ms | none |
| Groww | `last_trade_time` | last trade time | 1 ms | none |
| Dhan (unverified) | `last_trade_time` | last trade time | 1 s | none |

A last-trade time ages for as long as the instrument does not trade; a quote time ages only until the next packet. A one-second timestamp adds up to a second of apparent age. For these reasons no two brokers have comparable quote ages today, and the report refuses all six pairings rather than print a misleading ranking. Round-trip time is unaffected.

## Design decisions

| Decision | Reason |
| --- | --- |
| Go, HDR Histogram, Prometheus, Grafana | The plan's suggested stack. Go's `net/http/httptrace` exposes the connection phases directly. |
| Rate budgets enforced at half the documented rate by default | A request counted when sent can arrive closer to its predecessor than it was sent. The margin also leaves room for the operator's other use of the account. |
| A slot more than a quarter interval late is skipped | Sending late would bunch requests and distort both the budget and the pairing. |
| No retries | A retry hides a failure inside a latency figure. Safe reads could be retried, but then the sample would no longer be one request. |
| Halt a broker after repeated authentication failures | Repeating a rejected credential risks locking the account and cannot succeed. |
| Round-trip time summarises successes only | Failures are reported through the error rate and coverage. A timeout is not a latency. |
| Nearest-rank percentiles, order-statistic intervals | No distributional assumption; latency distributions are skewed and multi-modal. |
| p50 / p95 / p99 need 10 / 100 / 500 samples | At least five observations beyond the quantile. Below that the value is shown but flagged. |
| A run-to-run change is called significant only when the 95% intervals do not overlap | Conservative. With 520 samples and a tail that is 2% of requests, p99 intervals are wide: the 100 ms delay is detected at p50 and p95 and reported as `no_significant_change` at p99, although the point estimates differ by 100 ms. |
| Simulated tolerance 1 ms; loopback tolerance 25 ms | The first covers three-significant-figure histogram precision at these magnitudes; the second covers scheduling noise on a shared machine. Observed loopback error was about 0.5 ms. |
| Regular cash session Mon-Fri 09:15-15:30 IST | Used only to flag live runs outside it. Exchange holidays, muhurat and other special sessions are not modelled. |
| IST as a fixed +05:30 offset | India has no daylight saving; this avoids depending on a system time-zone database. |
| Synthetic instrument `SYN-NSE-EQ-0001`, symbol `SYNTHA` | Fixtures must not contain real instruments, prices or account data. Prices in mock responses are generated and never reported. |

## Fixture latencies

The mock's latencies are scripted: 30, 40, 50 and 60 ms for Dhan, Groww, Upstox and Zerodha, assigned in alphabetical order, with ±5 ms of seeded jitter and an extra 120 ms on every fiftieth response. **They carry no information about the brokers.** They are different from each other only so that the comparison logic has something to compare.

## Existing code not reused

The plan points to `Trading-High-Frequency/projects/09-latency-performance-lab`. On 2026-11-28 it was looked at only at the level of its file listing: it is a C++ project built with CMake, and no license file was found. A closer inspection of its interfaces and tests was not completed. With no license grant and a different language, **nothing was taken from it**, and this project does not depend on it. If a license is added, its measurement approach would be worth comparing with this one.

Nothing from SAAT or any other private infrastructure was used or inferred.

## Dependency and vulnerability checks

- Direct dependencies: `github.com/HdrHistogram/hdrhistogram-go` v1.4.0 (MIT), `github.com/prometheus/client_golang` v1.25.0 (Apache-2.0), `github.com/coder/websocket` v1.8.15 (ISC). The eleven modules linked into the binary, with versions and licenses read from their LICENSE files, are in `scripts/allowed-modules.txt`; `make lint` fails if the linked set changes.
- **Offline** (`make lint`): `go mod verify` against `go.sum`, `go mod tidy -diff`, the allowlist, and a secret scan written for this repository (`scripts/secretscan`).
- **Online** (`make vuln`, not part of offline CI): `govulncheck` v1.10.0 against the Go vulnerability database. On 2026-11-28 it reported 11 reachable standard-library vulnerabilities under Go 1.27.1 and **none** under Go 1.27.4, with none in third-party modules. `go.mod` therefore requires Go 1.27.4. This result goes stale; rerun it.
- `staticcheck` v0.8.2 and `govulncheck` are pinned in `tools/go.mod`, separate from the program's dependencies.
- GitHub Actions in the workflow are pinned by commit; the three hashes were checked against the upstream tags on 2026-11-28.

## Performance evidence

`reports/benchmarks.txt` holds benchmarks of the tool itself on the machine that generated it (Apple silicon, 10 cores, macOS, Go 1.27.4). One run on 2026-11-28 gave approximately:

| Benchmark | Result | Meaning |
| --- | --- | --- |
| Recording a sample | 3 to 5 ns | Negligible beside any network latency. |
| Rate-limiter grant, uncontended | 0.2 to 0.3 µs | Negligible. |
| Probe to a local TLS server, kept-alive | p50 30 to 50 µs, p99 0.1 ms | The measurement floor: no latency smaller than this can be resolved on this machine. |
| Probe to a local TLS server, new connection | p50 1 to 2 ms | Cost of a local TCP and TLS handshake. |
| Simulated baseline run | 55 to 100 ms for 25,040 observations | 44 minutes of virtual time. |

These are single runs on a machine doing other work, quoted as ranges across two runs. They are not targets or guarantees. No production SLA is claimed or implied.

## Known limits

- One instrument per run; NSE cash only in the fixtures. F&O, BSE and other segments are untested.
- The offset between the local clock and each broker's clock is not measured; it is declared by the operator or reported as unknown.
- A single vantage point. Results would describe one network path at one time.
- The budget audit can only see this tool's own requests. Another client on the same account consumes the same budget invisibly.
- Coarse Prometheus buckets make the dashboard's quantiles approximate; the stored summary is authoritative.
