# Architecture and contract v1

The estimate endpoint and CLI share a validation and evaluation service. The instrument master and gateway dependencies enter as versioned JSON snapshots. In fixture mode, replay time is 23 November 2026 at 10:00:02 IST. The market and the preview book carry independent source, effective date, UTC observation and ingestion times. The service rejects future ingestion, observations older than five minutes and effective dates outside the IST replay day. A missing or invalid market blocks estimates. A missing, stale, malformed or unmatched preview leaves the independent model available.

## Margin semantics

- **Gross** is the sum of modeled standalone requirements for each submitted leg.
- **Required** is the final requirement for the ordered basket. **Incremental** is the change from the starting portfolio. The only supported starting portfolio is flat, with zero starting requirement.
- **Available** is a separately supplied balance observation from the synthetic gateway. The model and the live basket endpoint leave it unknown.
- **Offset** is standalone gross less joint required on the same model, snapshot and shock grid. The model records signed losses for each expiry and shock. The preview adapters leave offsets unknown.
- **Initial** preserves the provider’s initial figure. **Peak** is the maximum modeled requirement over successive leg prefixes. A provider’s initial total alone cannot establish the intermediate peak.
- **Difference** is the preview’s final figure less the model’s final figure. A component difference requires an itemized preview reconciling to its total. Positive amounts mean the provider figure is higher. Unknown amounts serialize as null.

## Stress and ranking

For each spot shock of −5%, −2.5%, 0%, +2.5% or +5%, reprice each option at intrinsic value. Round the stressed spot to the nearest paisa, half up. Sum signed payout liabilities by expiry and take the worst nonnegative loss in each expiry bucket. Add the full long premium and ₹50 per short unit. Short premium proceeds receive no credit. The grid omits volatility, exercise timing, brokerage fees and market moves beyond its endpoints.

The solver preserves every baseline leg and its order. It tests a further-strike call above a short call or a further-strike put below a short put of the same expiry. It appends a purchase of one to four whole lots, bounded by remaining net short units for that expiry and option type, added premium, and total gross units. The request accepts at most eight unique legs and a snapshot at most 64 contracts. Each candidate adds at most one new contract. The baseline competes if feasible. An infeasible gross-unit limit can leave an empty ranking while the baseline quote remains available. Candidates sort by final modeled requirement, added premium and stable ID. Peak is reported separately. Exhaustive enumeration within these bounds requires no external solver.

## Interfaces and storage

`domain.py` defines the request, constraint, market, scenario and quote contracts. The request accepts only known fields, version 1.0, and positive integer quantities in underlying units. A supplied contract must have a valid lot size and its expiry must follow the evaluation date. Both modes reject existing-account assumptions before quoting. Request and scenario IDs use canonical ordered inputs. A quote ID also includes source evidence. HTTP returns 422 for schema, lot and capability errors, 409 for stale market inputs, 403 for a mode/permission error and 503 for a missing required file. A completed evaluation carries per-source status and overall coverage, including when every preview failed.

`previews.py` owns the two preview adapters and the fixed Kite transport. Only the service chooses a mode. The client cannot set a destination, account token, instrument mapping or execution mode in an estimate request. Live quotes retain the receipt timestamp. Broker observation time is unknown. `model.py` and the fixture adapter make no network calls.

No shared mutable portfolio or job queue is required. Request counts are process-local and lock-protected. The CLI replaces its exported demo JSON atomically. The API keeps previews in memory only. PostgreSQL and a persistent account store are outside the stateless MVP.
