# Trading India implementation plan

**Implementation planning pack · 30 projects · 28 November 2026**

India-focused trading technology portfolio integrating existing Go/Rust/Python engines with Indian market conventions and the Zerodha, Groww, Upstox and Dhan ecosystems. These are proposed implementation plans, not completed software. No account was accessed; no trades were placed.

## Shared engineering contract

- Default `TRADING_MODE=fixture`; optional `paper`, `sandbox` (only supported documented broker endpoints), and `live_read_only` (explicit consent and entitlement). No live execution mode in this planning pack. Mock unsupported sandbox functionality; never silently switch to a production host. Separate transport, secrets and storage per mode. Paper orders are not actual orders.
- Public CI and demos must be offline, deterministic and synthetic. Broker smoke tests are opt-in, read-only or explicitly sandbox-enabled, separate from CI. Use official auth, user-mediated consent and least privilege; never automate OTP/password entry, expose withdrawal/payout tools, persist raw access tokens in logs or include real holdings, account IDs, contract notes or licensed feeds in Git. Keep work separate from employer code, accounts and data.
- Broker capabilities, API plan entitlements, endpoint availability, fees, session policies and subscriptions are not assumed from having a brokerage account. Create a dated capability matrix and confirm account-specific access before connecting. Groww/Dhan MCP may include order actions: block write tools at the transport boundary; do not pass a generic arbitrary-tool proxy to an agent.
- Use fixed-point/decimal values for money, quantities and exchange price increments. Model INR; use UTC for persisted timestamps, Asia/Kolkata for presentation and session rules. Distinguish exchange/source timestamps from local receive time; do not invent sequence numbers or quote depth. Keep instrument and fee rules effective-dated.
- Data rights are a prerequisite, not an afterthought. Check exchange and provider terms for collection, private retention, derivation, AI use and redistribution. Do not scrape or bypass access controls. Use generated data unless permission is confirmed, and document retention and deletion. Do not publish real broker responses, screenshots, account balances or licensed market data.
- For retail order controls, verify the latest SEBI, relevant exchange and broker rules before implementing effective-dated policy. Track authentication, static IP requirements, order-rate windows, algo identification, registration and segment eligibility. No cross-account or cross-broker rate-limit evasion. The compliance project is a prototype, not certification. Any later live-execution feature would be separate work requiring broker authorization and professional compliance review.
- Reuse existing repository engines through pinned interfaces and adapters; inspect licenses and actual implementations before importing code. Do not fork 30 copies of OMS, pricing or validation logic. Prefer a local monorepo development workspace, shared schemas with compatibility tests, and minimal service boundaries for MVP. Introduce Kafka/Kubernetes only when a measured requirement justifies it.
- Every project provides `README.md`, `docs/architecture.md`, `docs/runbook.md`, a pinned dependency manifest, synthetic fixtures, a test suite, `.env.example` without secrets, and a reproducible demo. Use standard targets `make setup`, `make lint`, `make test`, `make integration-test`, `make demo`, `make report`. The implementation should actually create these targets; plans alone do not imply they exist.
- Measure rather than claim production performance. Report environment, sample sizes, data coverage, assumptions, reproducibility and known limits; research results are not investment advice or evidence of profitability. No recommendation to trade or real-capital deployment is required for acceptance.

## Provider integration references

These public documentation entry points were identified on 28 November 2026. Recheck exact capabilities, scope, pricing, rate limits, subscription, and permissions when implementing. Upstox has documented sandbox endpoints for place/modify/cancel, among others; no equivalent sandbox is assumed for other providers. Upstox and Zerodha official MCP products describe read-only access; Groww and Dhan may expose trading tools, which this portfolio intentionally excludes.

- [Zerodha Kite Connect](https://kite.trade/docs/connect/v3/)
- [Zerodha Kite MCP (read-only)](https://zerodha.com/products/mcp/)
- [Zerodha static IP guidance](https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip)
- [Groww Trading API](https://groww.in/trade-api/docs)
- [Groww MCP (includes write tools; deny in this repo)](https://groww.in/updates/groww-mcp)
- [Upstox Developer API](https://upstox.com/developer/api-documentation/)
- [Upstox order sandbox](https://upstox.com/developer/api-documentation/sandbox/)
- [Upstox MCP (read-only)](https://upstox.com/developer/api-documentation/mcp-integration/)
- [Upstox rate limits](https://upstox.com/developer/api-documentation/rate-limiting/)
- [DhanHQ developer docs](https://dhanhq.co/docs/v2/)
- [DhanHQ authentication and static IP](https://dhanhq.co/docs/v2/authentication/)
- [DhanHQ data API subscription and coverage](https://dhan.co/support/platforms/dhanhq-api/how-to-use-algo-in-dhan/)
- [DhanHQ MCP (includes write tools; deny in this repo)](https://docs.dhanhq.co/mcp/)
- [SEBI retail algo circular, 4 Feb 2025](https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html)
- [SEBI implementation timeline, 30 Sep 2025](https://www.sebi.gov.in/legal/circulars/sep-2025/extension-of-timeline-for-implementation-of-sebi-circular-dated-february-04-2025-on-safer-participation-of-retail-investors-in-algorithmic-trading-_96979.html)
- [NSE algo registration and current circular references](https://www.nseindia.com/static/trade/platform-services-non-neat-decision-support-tools-algorithm-trading)
- [NSE data sharing and usage policy](https://www.nseindia.in/static/market-data/nse-data-policy)

## Project index

| # | Category | Project |
|---:|---|---|
| 1 | brokerage | [Indian Multi-Broker Trading Gateway](multi-broker-trading-gateway/plan.md) |
| 2 | brokerage | [Indian Smart Order Router](smart-order-router/plan.md) |
| 3 | brokerage | [Broker API Performance Benchmark](broker-api-benchmark/plan.md) |
| 4 | brokerage | [Indian Brokerage OMS](order-management-system/plan.md) |
| 5 | brokerage | [Broker Authentication Gateway](broker-authentication-gateway/plan.md) |
| 6 | brokerage | [Indian Trading Terminal](trading-terminal/plan.md) |
| 7 | brokerage | [Indian Trade Settlement & Reconciliation Engine](trade-settlement-reconciliation/plan.md) |
| 8 | agentic | [Indian Multi-Broker MCP Gateway](multi-broker-mcp-gateway/plan.md) |
| 9 | agentic | [Agentic Trading Platform India](agentic-trading-platform/plan.md) |
| 10 | agentic | [Indian Financial Research Agent](financial-research-agent/plan.md) |
| 11 | agentic | [Indian Portfolio Intelligence Agent](portfolio-intelligence-agent/plan.md) |
| 12 | agentic | [AI Options Strategy Assistant](options-strategy-assistant/plan.md) |
| 13 | agentic | [Indian Market Intelligence Agent](market-intelligence-agent/plan.md) |
| 14 | quantitative | [Indian Equity Backtesting Platform](equity-backtesting-platform/plan.md) |
| 15 | quantitative | [Nifty Statistical Arbitrage Engine](statistical-arbitrage-engine/plan.md) |
| 16 | quantitative | [Indian Factor Investing Engine](factor-investing-engine/plan.md) |
| 17 | quantitative | [NSE-BSE Price Discrepancy Monitor](nse-bse-price-monitor/plan.md) |
| 18 | quantitative | [Indian Market Regime Detection Engine](market-regime-detection/plan.md) |
| 19 | quantitative | [Indian Paper Trading Platform](paper-trading-platform/plan.md) |
| 20 | derivatives | [Indian Options Intelligence Platform](options-intelligence-platform/plan.md) |
| 21 | derivatives | [Indian F&O Margin Optimization Engine](fo-margin-optimization/plan.md) |
| 22 | derivatives | [Indian Options Backtesting Engine](options-backtesting-engine/plan.md) |
| 23 | derivatives | [Indian Volatility Surface Engine](volatility-surface-engine/plan.md) |
| 24 | market-data | [Indian Market Data Aggregator](market-data-aggregator/plan.md) |
| 25 | market-data | [Indian Market Microstructure Lab](market-microstructure-lab/plan.md) |
| 26 | market-data | [NSE-BSE Instrument Master Service](instrument-master-service/plan.md) |
| 27 | market-data | [Indian Tick Data Replay Engine](tick-data-replay-engine/plan.md) |
| 28 | risk-compliance | [SEBI Retail Algo Compliance Engine](sebi-algo-compliance-engine/plan.md) |
| 29 | risk-compliance | [Cross-Broker Portfolio Risk Engine](cross-broker-portfolio-risk/plan.md) |
| 30 | financial-operations | [Indian Trading Tax & Cost Engine](trading-tax-cost-engine/plan.md) |

## Dependency-aware build order

These are dependency waves rather than calendar commitments. Projects within a wave can be developed in parallel. Start with mocks for downstream contracts when practical; implementation of all 30 is a substantial undertaking.

**Wave 1:** Broker Authentication Gateway, NSE-BSE Instrument Master Service.

**Wave 2:** Broker API Performance Benchmark, Indian Financial Research Agent, Indian Market Data Aggregator, SEBI Retail Algo Compliance Engine, Indian Trading Tax & Cost Engine.

**Wave 3:** Indian Multi-Broker Trading Gateway, Indian Market Intelligence Agent, NSE-BSE Price Discrepancy Monitor, Indian Volatility Surface Engine, Indian Tick Data Replay Engine.

**Wave 4:** Indian Brokerage OMS, Indian Multi-Broker MCP Gateway, Indian Equity Backtesting Platform, Indian Options Intelligence Platform, Indian F&O Margin Optimization Engine, Indian Market Microstructure Lab.

**Wave 5:** Indian Smart Order Router, Indian Trade Settlement & Reconciliation Engine, AI Options Strategy Assistant, Nifty Statistical Arbitrage Engine, Indian Factor Investing Engine, Indian Market Regime Detection Engine, Indian Paper Trading Platform, Indian Options Backtesting Engine, Cross-Broker Portfolio Risk Engine.

**Wave 6:** Indian Trading Terminal, Agentic Trading Platform India, Indian Portfolio Intelligence Agent.

## Recommended first vertical slice

Implement the instrument master, authentication gateway and compliance policy in fixture mode. Connect one Upstox sandbox order through the gateway and OMS, and one synthetic market-data stream to the terminal. Then connect the read-only MCP facade and paper agent. Expand other broker adapters only after the capability and permission checks. Keep the benchmark limited to documented read traffic; use mocks for load and failure experiments.
