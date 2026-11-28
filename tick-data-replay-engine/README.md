# Indian Tick Data Replay Engine

**Project 27/30 · `trading-india/tick-data-replay-engine`**  
Deterministic, offline-capable replay engine for synthetic and explicitly licensed private Indian-market tick recordings.

## Architecture

```mermaid
flowchart LR
    A["Synthetic / Licensed Capture<br/>(mda.market_event/v1 or trec.event/v1)"] --> B["Boundary Validator<br/>& Effective-Dated Registry"]
    B --> C["Immutable Segment Log<br/>(.jsonl / .trec + SHA-256 Chain)"]
    C --> D["ReplayManifest Verifier<br/>(trec.manifest/v1)"]
    D --> E["Deterministic Scheduler<br/>(event_ts / receive_ts + Tie-Breaks)"]
    F["Injected Clock<br/>(VirtualClock / RealClock)"] --> E
    G["FaultPlan<br/>(drop / delay / duplicate / disconnect)"] --> E
    E --> H["Dedup & Gap Detector<br/>(sequence / time / recorded gaps)"]
    H --> I["Bounded Queue → Consumer<br/>(Strategy / Gateway)"]
    E <--> J["Atomic ReplayCursor<br/>(trec.cursor/v1)"]
    E --> K["Metrics, Redacted Logs<br/>& Validation Report"]
```

## Quickstart (Offline, Zero External Dependencies)

Prerequisites: Go 1.27+ (`GOPROXY=off`), Python 3.9+ (for offline security/audit script), `make`.

```bash
make setup             # Build offline CLI binary (.cache/replay)
make lint              # gofmt + go vet
make security          # Offline dependency, network-isolation, secret & private-capture scan
make test              # Full unit, contract, scenario & race-detector test suite
make integration-test  # Required scenario & contract suites
make demo              # Reproducible local demo + failure scenario on fixtures/v1
make report            # Run scenarios + 25k-event benchmark -> out/validation-report.json
make ci                # Run all verification gates end-to-end
```

### CLI Commands

```bash
.cache/replay health --manifest fixtures/v1/manifest.json
.cache/replay verify --manifest fixtures/v1/manifest.json
.cache/replay run --manifest fixtures/v1/manifest.json --axis event_ts --speed 10 --clock virtual
.cache/replay run --manifest fixtures/v1/manifest.json --pause-after 15 --checkpoint out/cursor.json
.cache/replay run --manifest fixtures/v1/manifest.json --resume out/cursor.json --checkpoint out/cursor.json
.cache/replay run --manifest fixtures/v1/manifest.json --faults fixtures/v1/fault-plan.json
```

## Implemented vs Planned Scope

| Capability | Status | Notes |
|---|---|---|
| Immutable recording format (`jsonl` & compact binary `trec_bin`) | **Implemented** | Monotonic ordinals, per-event SHA-256 hash chain, CRC32 binary framing, self-checksummed `ReplayManifest` |
| Event-time (`event_ts`) and arrival-time (`receive_ts`) replay | **Implemented** | Explicit `receive_ts` fallback flagged when `event_ts` is absent; never coerced to zero |
| Speed control & injected clock (`VirtualClock`, `RealClock`) | **Implemented** | Deterministic virtual-time progression; stream SHA-256 invariant across speed factors |
| Deduplication, gap propagation & deterministic tie-breaks | **Implemented** | 6-level canonical comparator; recorded, sequence, time, and fault-injected `GapMarker` propagation |
| Atomic pause/resume checkpoints (`ReplayCursor`) | **Implemented** | Zero-skip, zero-duplicate multi-hop resume with `cursor_sha256` integrity checks |
| Deterministic fault injection (`FaultPlan`) | **Implemented** | `drop`, `delay`, `duplicate`, and `disconnect_gap` rules for strategy/gateway resilience tests |
| Prerequisite fixture adapters (`mda.market_event/v1`, `mda.instrument_map/v1`) | **Implemented** | Exact INR paise (`int64`), UTC timestamps, IST (`Asia/Kolkata`) session/effective dates |
| Throughput benchmark & validation report (`make report`) | **Implemented** | Measures 25,000-event JSONL vs `trec_bin` throughput and verifies cross-format SHA-256 identity |
| Apache Parquet / Arrow IPC storage adapter | **Planned** | Explicitly returns `UNSUPPORTED_CAPABILITY` in offline zero-dependency MVP |
| ClickHouse sink adapter | **Planned** | Explicitly returns `UNSUPPORTED_CAPABILITY`; localhost allowlist enforced |
| Live broker capture (`live_read_only`) | **Planned / Unverified** | Excluded from offline MVP; no broker APIs or accounts accessed; write tools permanently blocked |
| Parallel partition replay with deterministic merge (Stretch) | **Planned** | Multi-segment sequential load + canonical sort is implemented; parallel partitioned k-way merge is stretch work |

## Scope Limits & Safety Guarantees

- **Default `TRADING_MODE=fixture`:** All committed fixtures under `fixtures/v1/` are 100% synthetic (`data_rights: "synthetic"`, `synthetic: true`).
- **No private captures committed:** Enforced by both `TestNoPrivateCapturesCommitted` and `scripts/security.py`.
- **Network-free offline binary:** `scripts/security.py` verifies zero third-party Go modules and zero `net/` imports in `cmd/replay`.
- **No trading execution or broker credentials:** Order/write actions fail closed with `PERMISSION_DENIED` at the adapter boundary; live broker tests are explicitly marked **unverified**.

## Documentation & Examples

- [Architecture & Contracts](docs/architecture.md)
- [Operations Runbook](docs/runbook.md)
- [Assumptions, Sources & Benchmark Baselines](docs/assumptions.md)
- [Fixture Walkthrough & Sample Output](examples/walkthrough.md)
- [Implementation Plan](plan.md)
