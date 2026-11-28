# Assumptions and evidence

## Fixture capabilities as of 28 November 2026

The fixture supports one synthetic NIFTY European cash-settled option universe, four listed contracts, a five-minute observation window and a common settlement date. The bundled clock is 23 November 2026 at 10:00:02 IST. Observation and ingestion precede it by two seconds and one second respectively. The expiry cutoff is 15:30 IST on the listed date. Dates, lot sizes, prices, liquidity, timing and schedules are illustrative. All persisted event timestamps are UTC. The adapter performs no broker checks and uses no exchange data. Entitlements and rights for external data remain unverified.

The repo-local options intelligence and tax projects supplied plans at inspection. The F&O margin project has a separate stress-based estimator and synthetic snapshots. Here the versioned fixture bundles the fields needed for a standalone replay. The gross-notional margin proxy does not claim equivalence to that project's stress estimate or an exchange quote.

## Models and units

- Expiry P&L in paise is the sum of signed units times (intrinsic value minus entry premium), less a flat round-trip allowance of ₹20 per absolute lot per leg. There are no statutory or broker-specific rates. A negative premium debit is a credit. Nonnegative spot, no dividends and cash settlement are model assumptions.
- The deterministic Black–Scholes implementation uses actual UTC seconds divided by 365 days, flat continuous risk-free rate and fixture volatility per contract. Entry premium is an independent scenario input. An implied volatility calibration is outside this model. Delta is units, gamma is delta units per ₹1, vega and rho are ₹ per percentage point, theta is ₹ per calendar day. Analytical float outputs are distinct from integer cash flows.
- Five spot levels from −10% through +10% in 5-point steps provide expiry P&L and gross margin. The fixture sums long premium outlay and 12% of gross short notional, rounding upward to a paise. This proxy gives no spread credit. Margin and the maximum expiry loss measure different quantities.
- A missing premium or fee schedule prevents a net payoff. Missing IV makes aggregate Greeks unknown. A missing short-margin rate makes margin unknown on strategies containing a short. An explicit numeric zero may be a valid observed premium.
- The numerical workload uses European calls and puts with spot and strike ₹100, one year, rate 5% and volatility 20%. The reference call is ₹10.450583572185565 and the put ₹5.573526022256971. The validation report records calculated values, absolute error and environment. The fixture matched the references at double precision on CPython 3.12.15 arm64. A ₹1e−12 regression tolerance allows for rounding across math libraries. All inputs are fixed, with no RNG or seed.

## Source review

On 28 November 2026 the public Trading-Derivatives source archive was inspected for interfaces, pricing tests and license files. The simulator exposes a pricing protocol and tests unit-volatility vega. The Greeks engine exposes portfolio snapshots and tests vega per percentage point. The archive had no repository license file. No implementation from it was imported. The independently implemented formulas are checked against the textbook values and numerical differences. [Hedging simulator](https://github.com/vaibhavkapur/Trading-Derivatives/tree/main/options-hedging-simulator) · [Greeks engine](https://github.com/vaibhavkapur/Trading-Derivatives/tree/main/real-time-greeks-engine)

Dependency checks use release-specific PyPI vulnerability metadata captured in the dated local register. Offline verification checks installed versions and the captured advisory IDs. New advisories require a refreshed register. [PyPI JSON API](https://docs.pypi.org/api/json/)

## Pre-expiry research scenarios

The optional early-exit projection moves the valuation clock forward by a requested number of minutes and replaces spot with the supplied hypothetical level. Volatility, rates and the per-side depth assumption stay fixed. A time at or after settlement is rejected. The theoretical mid is rounded half-up to one paise per unit. Long positions close at mid minus the synthetic half-spread (floored at zero), short positions at mid plus half-spread. Each instrument's net units share one level of capacity. A partial or unknown fill leaves full-close P&L unknown. Both valuations deduct the original signed premium and the same round-trip fee allowance once. Depth is a synthetic scenario parameter, with no empirical fill-probability claim.
