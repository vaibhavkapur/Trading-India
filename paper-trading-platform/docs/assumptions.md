# Assumptions, Scope Limits & Verification Register

**Last verified:** 28 November 2026  
**Broker smoke tests:** Unverified (MVP runs entirely offline on synthetic fixtures).

## 1. Market & Simulation Assumptions

1. **Synthetic Fixtures Only:** All default instruments (`NSE:CASH:SYNTH_ALPHA`, `BSE:CASH:SYNTH_ALPHA`, `NSE:FO:SYNTH_IDX_FUT`), quotes, and order streams in `fixtures/v1/scenario.json` are purely synthetic. No real broker responses, account data, or licensed exchange feeds are stored or redistributed.
2. **Exact Fixed-Point Money:** All monetary figures are stored in integer INR paise (`1 INR = 100 paise`). Rounding uses integer half-up arithmetic (`MulDivRoundHalfUp`). Missing quote prices or stale marks leave `MarketPricePaise`, `UnrealizedPnLPaise`, and `EquityPaise` as `null` rather than coercing them to `0`.
3. **Timezones & Indian Sessions:**
   - All persisted timestamps use UTC (`RFC3339Nano`).
   - Session rules are evaluated in India Standard Time (`IST`, fixed `UTC+05:30`; India has not observed daylight saving time since 1945).
   - Default NSE/BSE equity sessions modeled: `PRE_OPEN` (`09:00–09:08 IST`), `PRE_OPEN_MATCH` (`09:08–09:15 IST`), `CONTINUOUS` (`09:15–15:30 IST`), `CLOSING` (`15:30–15:40 IST`), `CLOSED` otherwise and on weekends/holidays.
   - Holiday calendar in `internal/session/session.go` is an illustrative 2026 fixture list and must be synchronized with official annual NSE/BSE trading holiday circulars before real-calendar use.
4. **Fill Model Assumptions (`fill-model/v1.0`):**
   - **Latency:** Orders become eligible for matching only after `SubmittedAtUTC + LatencyMs` (default `50ms`).
   - **Liquidity & Partial Fills:** Per quote tick, executable volume is bounded by `floor(top_of_book_size * MaxParticipationPct / 100)` aligned to `LotSize` (default `50%`). Remaining quantity rests in `PARTIALLY_FILLED` state until filled by later ticks or cancelled.
   - **Price Improvement & Slippage:** Marketable limit orders receive touch price when `PriceImprovement=true`; adverse slippage (`SlippageBps`) shifts execution price away from the trader and rounds up to the instrument's `TickSizePaise`.
   - **No Queue-Position Modeling:** Top-of-book depth is modeled conservatively via participation percentage rather than full L3 order-book queue priority.
5. **Indian Transaction Cost Schedule (`in-charges/2026-11-v1`):**
   - Models illustrative Indian discount-broker equity delivery (`CNC`: ₹0 brokerage, 0.10% STT buy & sell, 0.015% buy stamp duty), intraday (`MIS`: min(0.03%, ₹20) brokerage, 0.025% sell STT, 0.003% buy stamp duty), NSE (0.00297%) vs BSE (0.00375%) exchange transaction charges, SEBI turnover fee (₹10/crore = 0.0001%), and 18% GST on `(brokerage + exchange txn + SEBI)`.
   - Exact broker plans, DP charges (CDSL/NSDL sell-side depository charges), state stamp-duty nuances, and latest NSE/BSE/SEBI circulars must be verified against official documentation before relying on simulated net P&L for cost forecasting.
6. **Stale-Data Guard:**
   - Any quote where `clock_utc - observed_at_utc > MaxStaleDuration` or `ingested_at_utc - observed_at_utc > MaxStaleDuration` (default `5000ms`) pauses matching for that instrument until a fresh quote arrives.
7. **Storage & Frontend Stack Notes:**
   - The offline MVP uses zero third-party Go modules (`GOPROXY=off`) with `MemoryStore`, durable `FileWALStore`, and an embedded zero-CDN HTML/JS/CSS dashboard + pure-Go RFC 6455 WebSocket server so `make ci` and `make serve` succeed completely offline.
   - A production-ready PostgreSQL DDL schema is included in `migrations/001_init.sql`, and `PostgresAdapterBoundary` explicitly returns `MISSING_CAPABILITY` until a reviewed PostgreSQL driver is linked.

## 2. Official References to Verify Before Opt-In `live_read_only` Use

- NSE/BSE market timings, tick-size, lot-size, and annual holiday circulars (see repository root [README.md](../../PLAN.md#provider-integration-references)).
- SEBI retail algorithmic trading circulars (4 Feb 2025 & 30 Sep 2025) and NSE data sharing/usage policy before connecting any external read-only market-data endpoint.
- Broker read-only API entitlements (Zerodha Kite Connect, Upstox Developer API, DhanHQ, Groww Trading API) — an active trading account does not guarantee API or market-data redistribution rights.
