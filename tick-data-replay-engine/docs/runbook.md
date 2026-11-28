# Operations Runbook — Indian Tick Data Replay Engine

## 1. Local Setup & Verification

```bash
cd tick-data-replay-engine
make setup             # Verifies Go 1.27 toolchain and builds .cache/replay offline
make ci                # Runs lint, security audit, unit+race tests, scenario tests, and report
make demo              # Runs local synthetic demo including failure scenario
```

## 2. Mode Configuration

Modes follow the shared repository contract (see `.env.example`):

| `TRADING_MODE` | Synthetic Fixtures | Licensed Private Captures | Live Order Writes |
|---|---|---|---|
| `fixture` (default) | Permitted | **Rejected (`PRIVATE_CAPTURE_REJECTED`)** | Blocked (`PERMISSION_DENIED`) |
| `paper` | Permitted | Opt-in (`--allow-private` + non-empty `license_ref`) | Blocked (`PERMISSION_DENIED`) |
| `sandbox` | Permitted | Opt-in (`--allow-private` + non-empty `license_ref`) | Blocked (`PERMISSION_DENIED`) |
| `live_read_only` | Permitted | Opt-in + explicit entitlement (`UNSUPPORTED_CAPABILITY` in offline MVP) | Blocked (`PERMISSION_DENIED`) |

Never commit `.env`, raw access tokens, account IDs, or private captures. `.gitignore` excludes `.env`, `out/`, `.cache/`, `*.private.*`, and `captures/private/`.

## 3. Local Reset & Data Deletion

To clean all generated build caches, checkpoints, and reports:
```bash
make clean
```

To regenerate deterministic synthetic fixtures from scratch (reproduces identical SHA-256 digests for seed `20261128`):
```bash
make fixtures
```

### Licensed Private Data Retention & Deletion Procedure (Opt-In Only)
1. Store any future licensed private captures **outside** Git-tracked paths (e.g., an encrypted local directory or `captures/private/`, which is gitignored).
2. Confirm exchange/provider data rights before recording and record the agreement identifier in `provenance.license_ref`.
3. To delete a private recording set completely, remove its directory containing `manifest.json`, all referenced segment files, and any associated `ReplayCursor` files in `REPLAY_CHECKPOINT_DIR`, then run `make security` to verify zero private artifacts exist in the working tree.

## 4. Checkpoint Recovery Procedure

If a replay job is paused or interrupted by cancellation/timeout:
1. Inspect engine health and verify the target manifest:
   ```bash
   .cache/replay health --manifest fixtures/v1/manifest.json
   .cache/replay verify --manifest fixtures/v1/manifest.json
   ```
2. Resume from the last atomic cursor file:
   ```bash
   .cache/replay run --manifest fixtures/v1/manifest.json \
     --resume out/checkpoints/cursor.json \
     --checkpoint out/checkpoints/cursor.json
   ```
3. Verify `completed: true` and compare `stream_sha256` against the baseline report.
4. If the cursor file fails integrity validation (`CORRUPT_CHECKPOINT`), discard the corrupted cursor and restart cleanly from index 0 using the immutable manifest.

## 5. Common Failure Diagnosis

| Error Code | Typical Cause | Remediation |
|---|---|---|
| `INVALID_INPUT` | Malformed JSONL/JSON, crossed quote (`bid > ask`), negative quantity, sub-paise decimal, invalid `effective_date` | Inspect failing record line/field; regenerate or fix upstream fixture |
| `CHECKSUM_MISMATCH` | Tampered segment bytes, broken `prev_hash`/`record_hash` chain, CRC32 error, or cursor/manifest mismatch | Re-verify source recording with `.cache/replay verify`; do not replay tampered logs |
| `ORDER_VIOLATION` | Non-monotonic recording ordinals in a segment | Re-record segment with strictly increasing ordinals |
| `CORRUPT_CHECKPOINT` | Truncated or modified `ReplayCursor` JSON or `cursor_sha256` mismatch | Remove corrupt cursor file and rerun from clean start or prior verified cursor |
| `PRIVATE_CAPTURE_REJECTED` | `data_rights=licensed_private` loaded in `TRADING_MODE=fixture` | Switch to synthetic fixture for public/CI runs, or configure non-fixture mode with `--allow-private` and valid `license_ref` |
| `UNSUPPORTED_CAPABILITY` | Requested Parquet, ClickHouse, or live broker adapter not enabled in offline MVP | Use supported `jsonl` or `trec_bin` adapters |
| `PERMISSION_DENIED` | Path traversal in manifest segment path, write tool request, or non-allowlisted host | Check manifest relative paths and adapter allowlists |
| `SOURCE_UNAVAILABLE` | Missing file path or unreadable directory | Verify path exists and permissions are readable |

## 6. CI & Opt-In Policy

- Offline CI runs `make ci` with `GOPROXY=off`, `GOSUMDB=off`, zero external network calls, and zero credentials.
- No broker smoke tests are configured or executed in this MVP (`broker_live_tests: "unverified"`).
