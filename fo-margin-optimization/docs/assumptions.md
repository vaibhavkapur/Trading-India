# Assumptions and capability checks

Reviewed on 28 November 2026. All bundled examples are authored synthetic data. The NIFTY label provides context for the index-options universe. The fixture dates, lot of 50, session clock, premium and short add-on are demo parameters. The fixture calendar is intentionally independent of actual listed expiries. Expiry-day instruments are excluded. The flag for expiry within two calendar days is informational. Neither a session calendar nor a settlement engine is implemented.

## Provider coverage

- **Zerodha Kite Connect v3** documents a POST basket calculator with a position-inclusion flag, initial and final totals, and a separate per-order margin endpoint. The implemented adapter only calls the basket calculator with existing positions excluded, NFO and NRML. Contract tests exercise the wire format, rounding, denial responses and bounded retries. Live entitlement is unverified. [Kite margin calculation](https://kite.trade/docs/connect/v3/margins/)
- **Upstox v2** documents POST /charges/margin with a maximum of 20 instruments, whole lots and returned required/final amounts. Documentation mapped only. [Upstox margin details](https://upstox.com/developer/api-documentation/margin/)
- **Groww v1** documents an FNO basket calculator at POST /v1/margins/detail/orders and a separate available-user-margin read. Documentation mapped only. [Groww margin](https://groww.in/trade-api/docs/curl/margin)
- **DhanHQ v2** lists single and multi-order margin calculators and a separate funds endpoint. Its multi-order examples differ on the names of request fields. This adapter would need independent contract verification. [DhanHQ funds and margin](https://dhanhq.co/docs/v2/funds/)
- **Synthetic gateway v1** supplies a flat-account available balance plus initial, final and itemized amounts for two exact, ordered baskets. Coverage is deliberately sparse to exercise partial results. Its figures illustrate workflow behavior and have no broker attribution.

Kite documents an “all other endpoints” limit of ten requests per second. The adapter limits one service instance to one call per second and reports 429 responses without retry. The operator must account for any other consumers sharing the key. Authentication, subscription, NFO entitlement, current symbol mappings and rights to use the data are account-specific. Live mode requires the operator's explicit attestation, current mapping and credentials. No credentials or real account observations were used during validation. [Kite errors and rate limits](https://kite.trade/docs/connect/v3/exceptions/) · [Kite terms](https://kite.trade/terms/) · [NSE data usage policy](https://www.nseindia.in/static/market-data/nse-data-policy)

## Foundation review

Reviewed the upstream derivatives-margin-engine tree `019b3787244fcbe0058af1f6e6e92c4d1e2d954a`, its v1.0.0 data contracts and domain valuation tests. The project uses settlement marks, netting sets, collateral, variation margin and policy-specific offsets. Its test suite includes hand-calculated and diversification oracles. The repository root and engine tree listings contained no license file. This project uses its own small expiry-payoff model and synthetic inputs. [Upstream contracts](https://github.com/vaibhavkapur/Trading-Derivatives/blob/main/derivatives-margin-engine/docs/contracts.md) · [Domain tests](https://github.com/vaibhavkapur/Trading-Derivatives/blob/main/derivatives-margin-engine/tests/test_domain_valuation_and_im.py)

## Numerical evidence

The fixed workload includes a 50-unit naked short, a 50-unit vertical and the same vertical submitted hedge first. There is no RNG or seed. The hand calculations use the fixture strikes, premiums and short add-on. Seven expected amounts reproduced exactly in integer paise. This establishes a zero-paise regression tolerance for those fixture checks. Accuracy against exchange-certified or live broker margins remains unmeasured. [Validation sample](validation.json)
