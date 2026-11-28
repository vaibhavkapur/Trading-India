# Architecture

The CLI and FastAPI service share the same Pydantic request and result contracts. The HTTP layer injects a snapshot provider through `create_app(provider)`. Tests replace that provider to exercise unavailable data. The default loader only reads a packaged JSON file. A snapshot combines the synthetic instrument and quote feed, fee schedule and margin parameters under one schema version, effective date and clock. A new provider must validate the same contract at ingestion.

1. Require schema 1.0 and exactly one input representation. The language parser uses a bounded, full-match grammar. User text never enters a command, tool, URL or generated explanation.
2. Resolve each leg by expiry, strike in paise and right within the NIFTY universe. Reject an expired leg, ambiguous listing, mixed expiry, unavailable premium or stale snapshot. Convert signed lots with the matched contract's lot units.
3. Evaluate expiry cash flows at zero, every strike and each shocked spot. Payoff is piecewise linear between strikes. Above the highest strike its slope equals signed call units. A negative slope proves unbounded loss. Otherwise the minimum occurs at zero or a strike, even when all sampled stress prices miss it.
4. Evaluate European Greeks per unit, then aggregate with signed units. Apply a separate gross margin formula at each shocked spot. Retain an unknown Greek vector or margin as JSON null and explain the missing input.
5. Emit a versioned result with replay provenance, explanation and risk warnings. Stable IDs hash canonical JSON. The strategy ID covers ordered typed legs and schema. The scenario ID adds the entire snapshot and normalized valuation time. Correlation IDs identify individual HTTP attempts independently of repeatable result IDs.

Processing is synchronous and bounded to twelve legs, 4,096 fixture listings and five fixed shocks. There is no background work queue, durable portfolio state or credential store. The CLI exports reports using same-directory temporary files and atomic replacement per file. HTTP request counts and timings are process-local and lock-protected.

An optional early-exit request adds assumed future spot and elapsed time to the scenario ID. It reuses the same European pricer with reduced time to expiry. Closing price and size come from optional synthetic half-spread and depth fields, after netting units by instrument. The response distinguishes complete and partial fills and preserves the expiry analysis.
