# Assumptions and source review

Reviewed 28 November 2026. The fixture applies to 27 November 2026 in Asia/Kolkata. Listing IDs, ISINs, quotes, tick sizes, inventory and fee rates are synthetic. Rows follow a fixed sequence with no random generator. All persisted observation timestamps are UTC.

## Equity and cost assumptions

The fixture registry explicitly pairs an NSE EQ listing and a BSE A listing. Both represent one INR-denominated ordinary equity share. The mapping applies only to entries approved in this file for its session date. An ISIN or a matching symbol alone cannot establish series equivalence. Holidays, intraday session windows, corporate actions and exchange-specific trading restrictions require additional reference data.

Only the displayed top level is available. Size can disappear between observations. Gross and net refer to the full matched number of shares. The configurable five-basis-point charge per leg is an illustrative aggregate. It does not itemize actual brokerage, tax, stamp duty, impact, borrow costs or settlement charges. Inventory is a dated synthetic input. Actual settlement, stock borrow and short-sale eligibility are unverified.

## Foundation and upstream checks

- Inspected the reference Go project's VenueBook, InstrumentSpec, VenueFee and scenario tests for simulated failures, deterministic replay and store errors. Its contracts use crypto pairs, quote assets and venue balances. The retrieved archive contained no license file at the repository root or under this project. The equity monitor uses an independent implementation. [Reference project](https://github.com/vaibhavkapur/Trading-Software/tree/main/projects/12-cross-exchange-arbitrage-monitor)
- Inspected the sibling aggregator's v1 quote model and the instrument master's listing model. Their Go packages are internal. This project uses self-contained fixture contracts for book sides, executable sizes, exchange/receive/ingest timestamps and venue-specific cash listings. The sibling tax project was plan-only at implementation time. Direct interoperability with deployed services has not been tested. [Aggregator](../../market-data-aggregator/plan.md) · [Instrument master](../../instrument-master-service/plan.md) · [Cost engine](../../trading-tax-cost-engine/plan.md)
- Broker and exchange endpoints, credentials, subscriptions, data rights, and account entitlements were unused and remain unverified. Only local synthetic fixture replay is enabled. Source entry points for future permission review are in the [shared register](../../PLAN.md#provider-integration-references).
- The offline module scan uses the stdlib and toolchain entries of the official Go module vulnerability index retrieved on 28 November 2026. The project pins Go 1.27.4 and has no third-party modules. [Go advisory index](https://vuln.go.dev/index/modules.json.gz)
