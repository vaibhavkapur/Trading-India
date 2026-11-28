# Architecture and interfaces

The unit of work is a complete fixture replay. The loader checks the schema, execution mode, universe, listing terms, lot intervals, provider keys and timestamps before exposing a snapshot. The service indexes current and prior quotes by validated provider key and iterates the contract master, so a missing quote still produces a visible contract. Future listings are omitted.

| Boundary | Implementation | Contract |
|---|---|---|
| Instrument master and source adapter | `domain.py`, `fixtures/nifty.json` | `options-intelligence/v1` envelope, NIFTY series, listing dates, a half-open lot history and explicit quote units |
| Canonical contract | `OptionContract` | Stable `OPT:NIFTY:YYYYMMDD:C-or-P:STRIKE_4DP`; source keys are aliases. The lot rule effective at listing remains attached until expiry. |
| Valuation | `ChainSnapshot` | Source, valuation clock, underlying observation, spot, OI unit, individual quote observation and ingestion clocks. Snapshot identity combines source, universe and UTC valuation time. |
| Analytics | `analytics.py`, `pricing.py` | `QuoteQuality` keeps all flags and quote age. `GreekEstimate` carries a status and nullable values. Rows inherit schema, mode, source and valuation time from the envelope. |
| Presentation | `reports.py`, `web/`, `server.py` | Dashboard and report share the API chain. Single-lot payoff samples come from the same decimal calculation used by the API. |

### Read interface

| GET route | Result |
|---|---|
| `/` | Self-contained dashboard |
| `/health` | Loaded snapshot, mode, priced/total contracts, model failure counts, oldest observed age, completed request counts by outcome and cumulative handler time |
| `/api/v1/chain` | Rows, baseline identity, quote lineage, vendor and model values, parity diagnostics, expiry term structure, local alerts |
| `/api/v1/capabilities` | Dated documentation inventory and broker verification status |
| `/api/v1/payoff` | One `contract_id`, one to 32 repeated `settlement` parameters in INR, optional signed `lots` from –1,000 to 1,000 excluding zero. Returns exact P&L for each scenario. |

HTTP errors include a stable code and correlation ID. Invalid queries return 400, unknown routes/contracts 404, blocked methods 405, and unavailable payoff premiums 422. Ingestion returns `invalid_input`, `unsupported_schema`, `unsupported_capability`, `permission_denied` or `source_unavailable`. Partial data yields field-level statuses such as `stale_input`, `missing_quote`, `missing_baseline`, `stale_spot` and `outside_price_bounds`. A service built from an invalid source fails startup.

### Operational boundaries

Startup validates and computes the replay once. Each GET reads that snapshot. A synchronous loopback listener serializes local requests, bounds query sizes, uses a five-second socket timeout and keeps aggregate counters in memory. Logs contain only generated correlation IDs, status, outcome and duration. The handler omits query strings and request bodies. Reports are replaced atomically. The source, scanner and test suite operate offline. There are no broker transports, writes, queues or background pollers.

The adjacent instrument master currently scopes derivative fixtures to FIXINDEX. The market-data aggregator’s current fixture registry accepts cash instrument mappings. The volatility-surface prerequisite was a plan at inspection. Versioned local contracts allow NIFTY replay independently of those services. See the [foundation review](assumptions.md) for interface conventions.

