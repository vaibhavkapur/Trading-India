# Assumptions & Provider Verification Register — Indian Trading Terminal (06/30)

**Baseline date:** 28 November 2026

## 1. Synthetic Scope & Unverified Live Integrations

- **Synthetic data only:** All accounts (`acc-zerodha-01`, `acc-upstox-01`, `acc-groww-01`, `acc-dhan-01`), instruments (`NSE:CASH:FIXCO`, `BSE:CASH:FIXCO`, `NSE:CASH:SYNTHBANK`, `NSE:CASH:INDTECH`, `NSE:CASH:STALECO`, `BSE:CASH:NOQUOTE`), quotes, holdings, positions, and fee schedules in `fixtures/v1/` are 100% synthetic.
- **Live broker API verification status:** **UNVERIFIED.** No real brokerage credentials were used, no live endpoints were contacted, and live order placement is intentionally blocked across all layers (`LIVE_WRITE_UNAVAILABLE`).
- **Data rights:** No exchange or broker market-data feed was scraped, stored, or redistributed.

## 2. Broker Capability Matrix (Dated 2026-11-27 / Baseline 2026-11-28)

| Broker | Reference URL | Documented Order Sandbox Assumed | Live Write in This Repo |
|---|---|---|---|
| Zerodha (Kite Connect) | https://kite.trade/docs/connect/v3/ | No (paper/fixture only) | Prohibited |
| Upstox (Developer API) | https://upstox.com/developer/api-documentation/sandbox/ | Yes (`api-sandbox.upstox.com`, opt-in only, simulated offline in CI) | Prohibited |
| Groww (Trading API) | https://groww.in/trade-api/docs | No (paper/fixture only) | Prohibited |
| DhanHQ (v2 API) | https://dhanhq.co/docs/v2/ | No (paper/fixture only) | Prohibited |

Before enabling any opt-in sandbox or live read-only adapter against a real brokerage account, re-verify:
1. Active API plan entitlements, data subscriptions, and rate limits.
2. Static IP / SEBI retail algo compliance requirements (SEBI circular 4 Feb 2025 & 30 Sep 2025 timeline extension).
3. Exchange data retention and display terms (NSE data policy).

## 3. Exchange Session & Monetary Conventions

- **Timezone:** Persisted timestamps use UTC (`RFC3339`); Indian equity session classification uses `Asia/Kolkata` (IST, UTC+05:30):
  - `09:00–09:15 IST`: `PRE_OPEN`
  - `09:15–15:30 IST`: `OPEN`
  - `15:30–15:40 IST`: `CLOSING`
  - `15:40–16:00 IST`: `POST_CLOSE`
  - Weekends & dates in `fixtures/v1/holidays.json`: `HOLIDAY`
  - Otherwise: `CLOSED`
- **Monetary math:** All prices, charges, margins, and P&L values are stored as exact integer paise (`int64`, 1 INR = 100 paise) with half-up integer rounding (`domain.MulDivRound`) and overflow checks (`domain.SafeMul`). Missing/unknown values are represented as JSON `null` (`*int64`), never coerced to `0`.
- **Fee schedule (`in-eq-2026-11-synthetic`):** Effective-dated synthetic NSE/BSE cash-equity charge schedule approximating retail Indian CNC/MIS brokerage, STT, exchange transaction fee, SEBI fee, stamp duty, and 18% GST for deterministic preview tests. Recheck current statutory/broker rates before any non-synthetic deployment.
