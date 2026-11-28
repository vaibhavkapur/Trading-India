# Assumptions and source register

Reviewed 28 November 2026. All rates, lots, strikes, expiry dates, quotes, OI, vendor Greeks and clocks in this project are synthetic. Only fixture mode is implemented. The inventory records public interfaces. No account entitlement, sandbox chain, live request or redistribution right was tested.

## Valuation and data quality

- European cash-settled calls and puts use Black–Scholes–Merton with continuous risk-free rate 6% and dividend yield 1.2%. Forward is spot × exp((r−q)T). The valuation time is the replay snapshot. T is elapsed seconds to the fixture expiry at 15:30 Asia/Kolkata divided by 31,536,000. Expiry dates are enumerated in the master. No exchange holiday or expiry-cycle inference is applied.
- Ingested timestamps require explicit offsets. The API emits UTC. Each observation must be known by its ingestion time and each ingestion by its snapshot. A zero-age observation is valid. Missing observation times remain unknown. A quote or underlying older than 30 seconds suppresses model estimates.
- Input prices are exact decimal INR strings (up to two decimal places). Midpoints retain half-paise precision. The transcendental pricing model uses binary floating point. Serialized theoretical parity and forward values carry explicitly rounded decimal INR. IV is an annual fraction. Vendor IV is in percent and remains in the vendor namespace.
- Delta and gamma are per ₹1 spot move and its square. Vega and rho are per one percentage-point move in volatility and the rate respectively. Theta is per calendar day. All model outputs refer to one underlying unit. The fixture vendor’s delta is per unit. Other raw vendor fields, if supplied, require their own unit mapping before comparison.
- IV uses bounded bisection up to 500% annual volatility with 72 iterations. A premium at or beyond strict discounted model bounds, or a root outside the bracket, has a specific status and null estimates. Expiry at or before valuation, missing sides, nonpositive quotes, crossed markets and stale inputs suppress model pricing. A parity discrepancy is reported independently of the individual-leg IV status.
- Parity compares discounted spot minus discounted strike with the interval [call bid − put ask, call ask − put bid]. A residual outside that interval exceeding ₹0.05 flags the pair. ATM term structure selects the listed strike nearest the expiry forward (lower strike on ties). Both legs must have valid IV and pass parity for a mean to be shown.
- Lot schedule intervals are [from, until). The listing date selects the effective lot rule. The October-listed series keeps 50 units after the fixture changes to 65 units for November listings. This tests effective dating and makes no claim about actual NSE lot history.
- OI is explicitly denominated in contracts or underlying units. Delta uses the same normalized contract, source, OI unit and IST session across two strictly ordered snapshots. Both OI observations must exist, be fresh against their own clocks and increase in time. A positive, zero or negative delta is a measurement. An unavailable change is null with its reason.
- Each payoff uses a signed lot count and the valid reference mid: `(intrinsic at settlement − mid) × historical lot × lots`. Scenario prices are independent of the valuation model. The UI shows one long lot. The API supports short lots. Local alerts describe data-quality issues and stay in the replay.

## Broker and exchange checks

The [machine-readable capability inventory](../fixtures/providers.json) accompanies the API. Provider terms and account permissions would require a new check for any connected adapter.

- Upstox documents a bearer-authenticated put/call chain by underlying and expiry, with OI, top bid/ask and Greeks. API request limits and live-feed capacity have separate rules. [Option chain](https://upstox.com/developer/api-documentation/get-pc-option-chain/) · [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/)
- Dhan documents an option chain with OI, Greeks and top bid/ask. Data API access and repeated-request limits apply. [Python SDK chain interface](https://dhanhq.co/docs/DhanHQ-py/api/_option_chain/) · [Rate-limit changes](https://dhanhq.co/docs/v2/releases/) · [Data subscription](https://dhan.co/support/platforms/dhanhq-api/how-to-use-algo-in-dhan/)
- Groww documents an active API subscription and a chain with OI, last price and Greeks. Order book fields appear on the quote interface. A future adapter would need a timestamp-aware join for two-sided valuation. [Prerequisites](https://groww.in/trade-api/docs/curl) · [Live data](https://groww.in/trade-api/docs/curl/live-data)
- Kite Connect documents instruments and batched full quotes, including OI and depth. A chain can be assembled using contract metadata and quote keys. Account-specific data access is unverified. [Quotes and instruments](https://kite.trade/docs/connect/v3/market-quotes/) · [Plans](https://zerodha.com/products/api/)
- NSE’s data policy assigns usage and redistribution rights through the relevant agreement. The repository contains generated data only. [NSE data policy](https://betanseapi.nseindia.com/static/market-data/nse-data-policy)

## Foundation review

- Inspected the OMDP v1 contract definition and pricing/IV tests. The local adapter follows its stable ID shape, strict time-zone handling and ACT/365F convention. The fixture sets INR, NSE terms and effective-dated lots. Inspected archive SHA-256 `1f27597aff0c55cc38ea9ab4af0ab3768daeb6b3def0a581560582a5680c3b60`. [Options Market Data Platform](https://github.com/vaibhavkapur/Trading-Data-Infrastructure/tree/main/options-market-data-platform)
- Inspected the Greeks engine’s portfolio scope, analytical pricing and finite-difference test interface. The fixture MVP uses the same textbook oracle, plus independent bump-and-revalue tests of all five sensitivities. Neither inspected archive exposed a license file at the project or repository root. No external project code was imported. Inspected archive SHA-256 `d537fb5ea24d8e08281fa195db43cedbb2044e43a3236e3295d26a14e33f4df0`. [Real-Time Greeks Engine](https://github.com/vaibhavkapur/Trading-Derivatives/tree/main/real-time-greeks-engine)

## Numerical evidence

The fixed workload uses S=K=100, T=1, r=5%, q=0 and σ=20% for both rights. The reference call is 10.450583572185565 and put is 5.573526022256971. The measured maximum absolute price error on Python 3.9.6/macOS arm64 was 1.43×10⁻¹⁴ INR (rounded up); maximum IV error was 1.82×10⁻¹³ in annual fraction. The regression tolerances are 10⁻¹⁰ INR and 10⁻⁹ in IV, allowing small differences across math libraries. The fixture generator and oracle are deterministic with no random seed. The report records the actual interpreter, machine, workload, fixture hash and per-right errors on each run.

