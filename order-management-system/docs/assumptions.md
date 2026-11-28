# Assumptions and verification

Recorded on **28 November 2026**. The fixture session is **27 November 2026**. All quantities, fills, instrument tokens and IDs used in the demo are synthetic.

## Capabilities and source register

| Provider or contract | Implemented coverage | Verification |
| --- | --- | --- |
| Gateway catalog v1 | Pinned NSE/BSE FIXCO tokens, tick paise, lot units, quantity cap and November effective window | Snapshot of the sibling gateway fixture; tested without that service running |
| Instrument master | Effective-dated lot and tick captured at placement through the gateway fixture contract | Independent sibling service has a different synthetic universe and canonical ID format; no runtime crosswalk or network lookup |
| Upstox | Synthetic cash DELIVERY maps to D. Versioned envelope accepts a synthetic sandbox v2 success response with a broker order ID | Official sandbox and place/modify/cancel pages reviewed. Remote endpoints, permissions and accounts unverified |
| Zerodha | Synthetic cash DELIVERY maps to CNC | Fixture mapping covered by contract tests. Remote access unverified |
| Groww, Dhan, leveraged products and F&O | Requests return an explicit unsupported capability | No provider calls or verified segment entitlement |

The gateway snapshot defines NSE lots of one and a five-paise tick, and BSE lots of five and a ten-paise tick. These values describe this catalog only. The fixed session starts its simulated gateway clock at 04:00 UTC. Observations and ingestion timestamps are distinct. The script uses a deterministic ingestion clock, while the running desk records actual UTC receipt time.

The sibling instrument service and gateway have independent synthetic identities. The OMS pins the gateway's instrument contract as its integration seam. A future master adapter must explicitly establish a dated identity mapping. [Gateway catalog](../../multi-broker-trading-gateway/fixtures/catalog.json) · [Instrument master](../../instrument-master-service/plan.md)

Upstox documents sandbox support for place, modify and cancel. The sandbox receipt fixture follows the v2 success payload. No broker fill feed, broker-assigned event sequence, credentialed connection or real fill is assumed. The simulator supplies its own ordered snapshots. [Sandbox capability list](https://upstox.com/developer/api-documentation/sandbox/) · [Place](https://upstox.com/developer/api-documentation/place-order/) · [Modify](https://upstox.com/developer/api-documentation/modify-order/) · [Cancel](https://upstox.com/developer/api-documentation/cancel-order/)

The referenced Trading-Software checkout was inspected for domain transitions, outbox behavior, duplicate-fill and reconciliation tests. Its OMS directory and repository root had no license file. This implementation imports no source from that checkout. The vendored SQL drivers and browser bundles retain their upstream licenses. [Referenced foundation](https://github.com/vaibhavkapur/Trading-Software/tree/main/projects/07-trading-order-management-system)

The service runs on a trusted single-user machine with loopback-only HTTP. It models a single synthetic session and book. Commercial market data, actual order routing, exchange calendars, funds, retail algo policy and account entitlements are outside this scope.

## Measured workload

The named workload contains 24 ordered actions over five accepted orders, two invalid placements, a fill redelivery, an amendment, two cancel races/confirmations and an uncertain receipt. The SHA-256 of the embedded script identifies the workload without a random generator. The benchmark runs the script 20 times in fresh durable SQLite databases. The saved sample on Go 1.27.1, Darwin arm64 measured **9.278 ms median** and **11.248 ms p95** per script. For a comparable host, investigate a 20-run p95 above twice that reference (22.496 ms). Timing varies with local storage and machine load. The correctness target is identical order views after every replay and all fixture assertions passing. [Raw timing samples](../examples/benchmark.json) · [Validation report](../examples/validation-report.json)

The offline dependency check covers four vendored runtime packages at their exact versions. OSV returned zero package matches on the recorded date. The snapshot excludes the host toolchain, operating system and independent transitive C-library advisories. [OSV query API](https://google.github.io/osv.dev/post-v1-querybatch/) · [Checked-in snapshot](../security/dependencies.json)
