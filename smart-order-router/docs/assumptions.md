# Indian Smart Order Router — Assumptions and Verification Register

**Last updated:** 28 November 2026  
**Baseline reference:** [Repository engineering contract and source register](../../PLAN.md#provider-integration-references)

## 1. Execution Scope and Non-Guarantees

- **No Best-Execution Promise**: The router performs deterministic, explainable, multi-factor selection under explicit user-configured constraints and weights. It does not guarantee best execution, price improvement, or profitability.
- **Offline Synthetic MVP**: All broker accounts, margin balances, market quotes, health telemetry, and order corpora under `fixtures/` are 100% synthetic (`"synthetic": true`).
- **Broker Live/Sandbox Tests**: **UNVERIFIED** — no real brokerage accounts, credentials, live market feeds, or external broker endpoints were called during implementation or CI verification.

## 2. Indian Market & Regulatory Assumptions (Synthetic Fixtures)

| Topic | Modeled Assumption | Source / Recheck Requirement |
|---|---|---|
| Currency & Price Units | Exact integer paise (`1 INR = 100 paise`); equity tick size `₹0.05` (`5` paise); NIFTY option lot size `75`. | Recheck NSE/BSE lot size & tick size circulars via Instrument Master before any non-fixture use. |
| Timezones | Persisted timestamps in UTC (RFC3339); presentation timestamps in `Asia/Kolkata` (`+05:30`). | Engineering contract baseline. |
| Margin Rules | Synthetic cash equity CNC buy = 100% notional; MIS intraday = 20% SEBI peak-margin floor (5x max leverage); option buy = 100% premium; short option = conservative 4x premium proxy. | Replace with Indian F&O Margin Optimization Engine adapter for real SPAN + Exposure calculations. |
| Statutory Charges | Effective-dated versioned schedules (`2026.10.1`) modeling Zerodha, Upstox, Dhan, Groww brokerage caps, STT, NSE/BSE exchange transaction fees, SEBI ₹10/crore turnover fee, buy-side stamp duty, 18% GST, and CNC sell DP charges. | Verify current Finance Act STT rates, NSE/BSE transaction fee circulars, and broker tariff cards against official docs before live/read-only use. |
| Retail Algo Rate Limits | Enforced at BOTH per-account level and cross-broker global entity level (`ERR_RATE_LIMIT_EVASION_BLOCKED`) so routing policy cannot split or shift orders across brokers to evade SEBI retail order-rate windows. | Verify latest SEBI retail algo circular (4 Feb 2025 / 30 Sep 2025 extension) and exchange order-per-second thresholds. |
| Broker Capabilities | Capability matrix models Zerodha, Upstox, Dhan, Groww; only Upstox has documented order sandbox endpoints (`mode=sandbox`), while Groww fixture is restricted to `EQ_CASH`/`NSE`/`LIMIT` to verify explicit `ERR_MISSING_CAPABILITY` handling. | Verify account-specific API plan entitlements and static IP registration against Zerodha Kite Connect, Upstox Developer API, DhanHQ v2, and Groww Trading API docs. |
| Ambiguous Acknowledgment Safety | Any timeout or ambiguous response after write dispatch locks `client_order_id` in `UNKNOWN_PENDING_RECONCILIATION` in the durable journal and strictly blocks cross-broker retries (`ERR_AMBIGUOUS_ACK_NO_REROUTE`) until reconciled. | Core OMS/Gateway safety invariant. |

## 3. Prerequisite Dependency Strategy

Per `plan.md` Section 2, prerequisite projects (`multi-broker-trading-gateway`, `market-data-aggregator`, `trading-tax-cost-engine`, `fo-margin-optimization`) are decoupled behind versioned fixture contracts (`sor.accounts.v1`, `sor.quotes.v1`, `sor.fees.v1`, `sor.health.v1`, `sor.corpus.v1`). Live adapters can plug into `domain.RoutingSnapshot` and `store.JournalStore` without altering core routing, scoring, or safety invariants.

## 4. Provider Documentation Entry Points (Checked Against Repo Baseline, 28 Nov 2026)

- Zerodha Kite Connect v3: `https://kite.trade/docs/connect/v3/`
- Zerodha Static IP guidance: `https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip`
- Upstox Developer API & Sandbox: `https://upstox.com/developer/api-documentation/sandbox/`
- Upstox Rate Limits: `https://upstox.com/developer/api-documentation/rate-limiting/`
- DhanHQ v2 Developer Docs: `https://dhanhq.co/docs/v2/`
- Groww Trading API Docs: `https://groww.in/trade-api/docs`
- SEBI Retail Algo Circular (4 Feb 2025): `https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html`
- SEBI Timeline Extension (30 Sep 2025): `https://www.sebi.gov.in/legal/circulars/sep-2025/extension-of-timeline-for-implementation-of-sebi-circular-dated-february-04-2025-on-safer-participation-of-retail-investors-in-algorithmic-trading-_96979.html`
