# Architecture — Indian Tick Data Replay Engine

## 1. Pipeline Overview

```text
Capture/fixture (mda.market_event/v1 | synth)
  -> boundary validator + effective-dated instrument registry
  -> immutable segment writer (.jsonl | .trec) with SHA-256 hash chain
  -> ReplayManifest verifier (segment digests + chain continuity + data rights)
  -> canonical deterministic sorter (6-key total order)
  -> replay scheduler (event_ts | receive_ts, injected clock, speed control)
  -> deduplicator + sequence/time gap detector + optional FaultPlan
  -> bounded delivery queue -> downstream Consumer
  -> atomic ReplayCursor checkpoints + redacted logs + ValidationReport
```

## 2. Versioned Data Contracts

All persisted contracts include an explicit `schema_version`, UTC timestamps, exact `int64` INR paise monetary values, and nullable pointers for unknown/absent fields (never coerced to zero).

| Contract | Schema Version | Key Fields & Invariants |
|---|---|---|
| `RecordedEvent` | `trec.event/v1` | `id`, `ordinal` (strictly monotonic >= 1), `event_ts?` (nullable UTC), `receive_ts` (UTC), `ingest_ts >= receive_ts`, `source_seq?` (nullable, never fabricated), `source`, `instrument` (`NSE\|BSE:CASH\|FO:<SYMBOL>`), `effective_date` (IST `YYYY-MM-DD`), `execution_mode`, `provenance`, `payload` or `gap`, `prev_hash`, `record_hash` |
| `ReplayManifest` | `trec.manifest/v1` | `manifest_id`, `recording_id`, `effective_date`, `execution_mode`, `provenance`, `format` (`jsonl` \| `trec_bin`), `segments[]` (relative path, SHA-256, `chain_prev_hash`, `chain_head_hash`, `chain_tail_hash`), `total_events`, self-checksum `manifest_sha256` |
| `ReplayCursor` | `trec.cursor/v1` | `cursor_id`, `run_id`, `manifest_id`, `manifest_sha256`, `time_axis`, `speed_factor`, `next_schedule_index`, `last_delivered_ordinal`, `last_delivered_event_id`, `last_delivered_ts`, counters, `running_stream_sha256`, `source_seq_state`, sorted `seen_dedup_keys`, self-checksum `cursor_sha256` |
| `GapMarker` | `trec.gap/v1` | `gap_id`, `source`, `instrument`, `reason` (`sequence_gap`, `time_gap`, `source_disconnect`, `fault_injected_drop`, `corrupt_frame_skipped`), `expected_seq?`, `observed_seq?`, `missing_count?`, `gap_start_ts`, `gap_end_ts`, `detected_at_ordinal` |
| `FaultPlan` | `trec.fault_plan/v1` | `plan_id`, `seed`, `rules[]` (`drop`, `delay`, `duplicate`, `disconnect_gap` targeting `target_ordinal` + optional source/instrument filters) |

## 3. Immutable Recording Formats

1. **JSONL (`jsonl`)**: One canonical JSON `RecordedEvent` per line, sealed with an unbroken SHA-256 hash chain (`prev_hash` -> `record_hash`) and whole-file SHA-256 recorded in `ReplayManifest`. Multi-segment recordings link `segment[i].chain_prev_hash == segment[i-1].chain_tail_hash`.
2. **Compact Binary TREC (`trec_bin`)**: 16-byte header (`TREC\x00\x01\x00\x00` + `uint64` count) followed by `[uint32 length][uint32 IEEE CRC32][lossless binary payload]` frames. Encodes every `RecordedEvent` field (including nullable pointers) with zero JSON parsing overhead on read while producing the **exact same `RecordHash` and `StreamSHA256`** as JSONL.

## 4. Deterministic Tie-Break Order

`engine.CompareEvents(a, b, axis)` defines a strict total order independent of input arrival order:
1. Primary axis timestamp (`event_ts` with explicit fallback to `receive_ts` if nil, or `receive_ts`).
2. Secondary timestamp (`receive_ts` when primary is `event_ts`; `event_ts` non-nil before nil when primary is `receive_ts`).
3. `source` (lexicographic ascending).
4. `instrument` (lexicographic ascending).
5. `source_seq` (present before absent, numeric ascending).
6. `ordinal` (unique monotonic recording ordinal ascending).
7. `id` (final cross-segment tie-breaker).

## 5. Zero-Skip, Zero-Duplicate Pause & Resume

The scheduler checkpoints at canonical source-event boundaries (`next_schedule_index = i + 1`). Each `ReplayCursor` captures:
- Exact stream checksum fold (`running_stream_sha256`),
- Exact `source_seq_state` per `(source, instrument)` for continuous sequence-gap detection across restarts,
- Exact `seen_dedup_keys` for continuous deduplication across restarts,
- Exact `last_delivered_ts` for continuous time-gap detection and virtual/real clock deltas.

Checkpoints are written atomically (`write temp -> fsync -> rename`) and fail closed with `CORRUPT_CHECKPOINT` or `CHECKSUM_MISMATCH` if altered or paired with a different manifest.

## 6. Package Layout

```text
cmd/replay/           # CLI entry point (gen-fixtures, verify, run, demo, report, health)
internal/domain/      # Contracts, INR paise math, IST session helpers, redaction, error codes, hashing
internal/storage/     # Immutable JSONL & binary TREC segment I/O, manifest builder/verifier
internal/adapters/    # mda.market_event/v1 & instrument registry adapters, fail-closed capability matrix
internal/clock/       # Injectable Clock interface (VirtualClock & RealClock)
internal/checkpoint/  # Atomic checksummed ReplayCursor persistence
internal/fault/       # Deterministic FaultPlan loader and matcher
internal/obs/         # Structured redacted JSON logger, correlation IDs, RunMetrics
internal/engine/      # Core deterministic replay scheduler, dedup, gap detection, bounded queue
internal/synth/       # Seeded Indian NSE/BSE synthetic tick generator
internal/report/      # Verification scenario suite and throughput benchmark runner
fixtures/v1/          # Committed 100% synthetic Indian-market fixtures
scripts/              # Offline security, module, network-isolation, secret & private-capture audit
```
