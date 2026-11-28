# Assumptions, Source Checks & Benchmark Baselines

**Last checked:** 28 November 2026  
**Execution environment:** Offline deterministic fixture mode (`TRADING_MODE=fixture`)

## 1. Design & Domain Assumptions

1. **Synthetic-Only Committed Data:** Every fixture in `fixtures/v1/` is deterministically generated (`seed=20261128`, `data_rights=synthetic`, `synthetic=true`). No real exchange ticks, broker responses, or private account data are committed or accessed.
2. **Exact Monetary & Unit Representation:** All Indian equity prices are stored as exact `int64` INR paise (`currency="INR"`, `price_unit="paise"`, `qty_unit="shares"`). Standard NSE/BSE cash-equity tick increments are modeled at 5 paise (`INR 0.05`). Missing prices, depths, exchange timestamps, and sequence numbers remain `null` (`nil`) rather than being coerced to `0`.
3. **Timestamps & Market Calendar:** All persisted timestamps are UTC RFC3339Nano. Trading session dates (`effective_date`) and regular cash-equity hours (`09:15:00`–`15:30:00`, Monday–Friday) are evaluated in `Asia/Kolkata` (`UTC+05:30`). Exchange holiday calendars are not fetched offline; effective dates are explicitly supplied in manifests and instrument registries.
4. **Scope Boundary (Cash Equities First):** MVP fixtures cover synthetic NSE and BSE cash equities (`NSE:CASH:*`, `BSE:CASH:*`). Schema validation also recognizes `FO` canonical IDs for deliberate future extension once F&O instrument master rules are verified.
5. **Zero-Dependency Offline Storage Formats:** Because public CI and local demos run completely offline (`GOPROXY=off`) with zero unvetted third-party Go modules, the MVP implements two verified immutable formats in pure Go stdlib:
   - `jsonl`: human-inspectable JSONL with per-event SHA-256 hash chain and file SHA-256.
   - `trec_bin`: compact binary `.trec` with per-frame CRC32 and file SHA-256.
   Apache Parquet/Arrow IPC and optional ClickHouse sinks remain explicitly marked **unimplemented** (`UNSUPPORTED_CAPABILITY`) until approved third-party dependencies and local infrastructure are added.
6. **Prerequisite Reuse Strategy:** `internal/adapters/mda.go` directly mirrors the `mda.market_event/v1` and `mda.instrument_map/v1` contracts implemented in sibling projects `../market-data-aggregator` and `../instrument-master-service` via versioned fixture files, allowing standalone execution without deploying a full platform stack.

## 2. Reference URLs & Entitlement Verification Status

The following public documentation entry points from `../../PLAN.md` were recorded on 28 November 2026. **No live endpoints were queried during this offline implementation; all broker live tests are unverified.**

- Zerodha Kite Connect: https://kite.trade/docs/connect/v3/
- Upstox Developer API & Sandbox: https://upstox.com/developer/api-documentation/
- Groww Trading API: https://groww.in/trade-api/docs
- DhanHQ Developer Docs v2: https://dhanhq.co/docs/v2/
- NSE Market Data Sharing & Usage Policy: https://www.nseindia.in/static/market-data/nse-data-policy
- SEBI Retail Algo Circular (4 Feb 2025): https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html

Before enabling `live_read_only` or recording any private market feed, operators must independently verify current exchange/broker data-retention clauses, API plan entitlements, rate limits, and static IP rules against official documentation.

## 3. Observed Benchmark Workload & Baseline

Recorded via `make report` on **28 November 2026** (not a production SLA):

- **Environment:** `go1.27.1`, `darwin/arm64`, `10` CPU cores
- **Workload:** `25,000` synthetic NSE/BSE cash-equity events, deterministic PRNG `seed=20261128`, `effective_date=2026-11-27`, unthrottled (`speed=0`) replay through bounded consumer queue with incremental SHA-256 stream hashing.
- **Cross-format checksum match:** `true` (`stream_sha256 = 7deef7722e979a757acb260d7697dda590e269eee393f5c816e1a883ba4825da`)

| Format | Segment Size | Write | Read + Verify | Replay Duration | Observed Replay Throughput |
|---|---:|---:|---:|---:|---:|
| `jsonl` | 21,389,552 B (20.40 MiB) | 247.07 ms | 266.19 ms | 79.17 ms | **315,775.68 events/sec** (257.66 MiB/sec) |
| `trec_bin` | 11,635,174 B (11.10 MiB) | 194.31 ms | 43.63 ms | 70.99 ms | **352,184.81 events/sec** (156.32 MiB/sec) |

**Observed target guidance for local regression checks:**
- `trec_bin` read+verify latency remains >4x faster than `jsonl` and ~45% smaller on disk for equivalent 25k-event workloads.
- Single-threaded replay throughput remains >100,000 events/sec on comparable arm64 hardware with full incremental SHA-256 stream verification enabled.
