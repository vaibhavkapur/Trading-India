# Fixture assumptions and source checks

Checked on 28 November 2026. All identifiers, rows, dates, price increments and lot sizes in the demo are synthetic. The generator has a fixed universe and uses no random numbers. An effective date means a change in the accepted fixture registry. It carries no assertion about a real Indian trading session, corporate event or real-world identifier assignment.

## Adapter capabilities

- **Zerodha** uses a documented CSV shape with `instrument_token`, `tradingsymbol`, exchange, segment and specification fields. The fixture cash slice is ordinary EQ series. Its missing ISIN can be enriched from other sources on the same day. NFO-FUT and NFO-OPT fixtures use `name` as the underlying. [Kite instrument file documentation](https://kite.trade/docs/connect/v3/market-quotes/)
- **Groww** uses a CSV projection with the exchange token, trading and underlying symbols, segment, series, ISIN, expiry and contract units. Tokens are strings. The synthetic exchange tokens are unique across venues within a broker snapshot. Any same-broker collision rejects the import. [Groww instruments documentation](https://groww.in/trade-api/docs/python-sdk/instruments)
- **Upstox** uses a BOD JSON array and the provider's `instrument_key`. The fixture contract interprets its numeric ticks as paise and converts them exactly to INR. Cash EQ and BE series are supported. Unit conventions for any future live feed require independent confirmation. [Upstox instrument files](https://upstox.com/developer/api-documentation/instruments/)
- **Dhan** uses the detailed CSV field family including `EXCH_ID`, `SECURITY_ID`, `SYMBOL_NAME` and `TICK_SIZE`. The fixture selects cash `E` / `EQUITY` records and treats `SYMBOL_NAME` as the listing symbol. [Dhan instrument list](https://dhanhq.co/docs/v2/instruments/)

Only generated projections were ingested and tested. No broker account, download endpoint, exchange calendar, data license, entitlement or right to redistribute provider files was verified. The service accepts local fixture manifests only. See the [shared engineering contract and source register](../../PLAN.md#shared-engineering-contract).

## Foundation review

The referenced security master documents Python/SQLite, separate security and listing identifiers, bitemporal queries and optional integrations. Its contracts and published test inventory informed the choice of explicit venue identity, half-open effective intervals and ambiguity errors. The inspected repository and project-level LICENSE paths returned 404. The Go broker mapping contract is independently implemented, with its own identifiers and no copied foundation code. Downstream clients can consume the v1 REST contract without running the foundation. [Foundation overview and test inventory](https://github.com/vaibhavkapur/Trading-Data-Infrastructure/tree/main/security-master-platform) · [Foundation contracts](https://github.com/vaibhavkapur/Trading-Data-Infrastructure/blob/main/security-master-platform/docs/contracts.md)

## Reproducibility and security baseline

The service pins Go 1.27.4 and uses standard libraries. The offline security check inventories the Go module graph, checks the compiler against a dated subset of the Go vulnerability index for standard library and toolchain fixes on the 1.27 release line, and scans project files for common credential patterns. The baseline records the compressed source index digest. Findings are conservative version comparisons, independent of code reachability. Refresh the baseline when changing release lines or assessing newly published advisories. [Go vulnerability database](https://go.dev/doc/security/vuln/database) · [Go release history](https://go.dev/doc/devel/release)

The acceptance workload alternates two dates for Zerodha token 77 over 10,000 lookups. The fixture correctness target is 10,000 expected identities. The report records OS, architecture, compiler version, sample size and mean nanoseconds per resolution. Compare timing with the checked-in example on a comparable machine. The sample establishes a local baseline only.
