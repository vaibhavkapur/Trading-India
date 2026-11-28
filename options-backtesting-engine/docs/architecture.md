# Data flow and contracts

The fixture adapter validates JSON schema version 1, synthetic provenance and capabilities before building a snapshot. A market envelope supplies the source, mode and schema version for its rows. The example configuration supplies the decision and exit schedules. The output envelope versions fills and settlements together. Contracts and quotes use stable IDs across reruns.

## Point-in-time data

- `ContractVersion` fixes the underlying, segment, option right, strike and expiry for a contract ID. A new version can change lot or tick. A query first requires the version to be effective, observed and ingested by the decision, and unexpired. The latest effective version wins, followed by observation and ingestion time.
- `HistoricalOptionQuote` attaches to a specific version. Only observations received by the decision are eligible. A quote for an older version cannot fill the new one. The latest eligible snapshot is authoritative, including its missing fields. Unknown depth remains null. Prices must align to the contract tick. A known bid and ask must have a positive spread.
- `MultiLegIntent` is a scheduled signal containing unique legs measured in lots. Select by contract ID or by underlying, right, strike and the intent's expiry. A selector with multiple eligible series is ambiguous. Two legs resolving to one contract would double-count its depth and fail validation.
- `LegFill` records side, time, contract version, quote and age, lots, units, price, fee, cash and margin. The signed cash movement already includes the fee. The report counts fees separately for reconciliation.
- `ExpirySettlement` references the exact fixing visible at the evaluation cutoff, contract version and originating fill. The settlement method determines cash and signed shares. The economic value includes shares valued at the fixing. A later fixing revision can affect a later report or training cutoff.

The storage adapter writes three typed Parquet tables plus a manifest into a private staging directory. A single directory rename publishes the market-content hash. DuckDB queries use bound values and fixed table names. Canonical UTC timestamps have second precision and sort chronologically. The CLI writes JSON by atomic replacement after evaluation. Timing and random job correlation IDs go to stderr, keeping the report reproducible.

## Execution and settlement

Legs execute in request order at the decision instant. Buys pay ask, sells receive bid. The stress scenario moves fills adversely in ticks and floors displayed depth after a percentage haircut. Each candidate is a separate counterfactual. Within an episode, the available cash after a fill must cover all reserved short margin. An unaffordable leg is rejected. With atomic entry any rejection or partial depth rolls back every proposed fill, fee and reservation. Partial entry retains independently affordable whole lots up to displayed depth.

A timed exit attempts the opposite side of each filled leg for its full quantity. A changed contract version, stale price, insufficient depth or insufficient cash to cover remaining reserves leaves the leg open through expiry. A successful close releases its entry reserve. Entry units fix the expiry exposure. Delivery adjustments to existing contracts are outside v1.

At expiry, intrinsic per unit is the positive part of spot minus strike for calls or strike minus spot for puts. Cash settlement posts signed intrinsic times units. In physical settlement an exercised long call receives shares and pays strike, while a long put delivers shares and receives strike. Shorts take the opposite obligations. OTM and ATM contracts deliver zero. Settlement reports the contractual obligations even if delivery funding or inventory would be insufficient. Unobserved fixings leave open versions and null P&L.

## Walk-forward evaluation

Each candidate replays the same independent non-overlapping episodes, with the same starting capital per episode. Starting with the second decision, the expanding training set contains only earlier expiries. Historical trials are evaluated again at the new decision's cutoff so unpublished or subsequently revised fixings cannot leak into selection. Candidates need a resolved trade, complete training P&L and the configured filled/requested lot coverage. Highest total training net P&L wins, with strategy ID breaking ties. An ineligible fold is recorded as skipped. Liquidity assumptions must match across candidates. The example's stress scenario is evaluated separately.

Held-out P&L uses the selected strategy and report cutoff. Entry counts, quoted/requested legs, filled/requested lots, resolved trades, profitable trades and unresolved outcomes preserve the denominators. A blocked intent has known zero cash flow. A filled, unresolved intent makes aggregate net P&L null. Known-only P&L remains available separately. Sums across episodes describe independent trials and do not compound. Replaying every expanding training history costs quadratic work in the number of episodes. The reference workload is intentionally small.
