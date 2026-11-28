# Assumptions and source checks

Reviewed 28 November 2026. The example date is 27 November 2026. The generated NSE and test BSE instruments, 5-paise tick, schedule, ages and thresholds are experiment parameters. Imported files must supply effective-dated instrument metadata, session classification, granularity and clock units. The program trusts the supplied session classification. It contains no exchange holiday calendar.

## Capability register

- The synthetic event source provides two displayed levels per side, optional share sizes, sequence and source time. The worked fixture deliberately removes some fields. The sampling experiment retains every Nth full snapshot. The BSE contract test also exercises a source with no depth.
- A private local file may declare event or sampled observations, zero to 20 levels and optional sizes. The operator must already have permission for the input, its local processing, derived output and retention. No entitlement is checked online. All broker or exchange-specific integrations and clock synchronization remain unverified.
- The synthetic control contains all generator updates. The sampling comparison measures the effect of one deterministic stride and phase. Real feeds may batch, conflate or omit updates. Neither rate is a measure of exchange-wide message traffic.
- Relative clock offset can dominate source-to-receive differences. A negative value remains visible. Staleness thresholds are fixture parameters. They require independent calibration for private inputs.

NSE’s published policy assigns use and distribution conditions to the subscriber’s agreement. No licensed dataset or provider endpoint was used to validate this implementation. [NSE Data Sharing & Usage Policy](https://www.nseindia.in/static/market-data/nse-data-policy)

## Foundation review

Inspected the upstream versioned event contract and C++ hand-worked test at commit `12a35bb75b7d4756b9e0e5088051f262ec4e0d62`. Its event model requires source timestamps and sequence numbers and supports L3 order IDs. Sparse broker snapshots can omit all three. The inspected tree listed no license file at the root or under this project. This lab imports no upstream code or fixtures. [Upstream contracts](https://github.com/vaibhavkapur/Trading-High-Frequency/blob/12a35bb75b7d4756b9e0e5088051f262ec4e0d62/projects/17-market-microstructure-analytics-engine/docs/contracts.md) · [Upstream tests](https://github.com/vaibhavkapur/Trading-High-Frequency/blob/12a35bb75b7d4756b9e0e5088051f262ec4e0d62/projects/17-market-microstructure-analytics-engine/tests/cpp/test_mmae.cpp)

The local aggregator and replay projects supplied planning contracts at implementation time. The lab’s versioned fixture is independently runnable. [Aggregator plan](../../market-data-aggregator/plan.md) · [Replay plan](../../tick-data-replay-engine/plan.md)
