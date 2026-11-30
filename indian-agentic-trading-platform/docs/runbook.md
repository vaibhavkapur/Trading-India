# Runbook

Local, fixture-mode operation. Everything binds to 127.0.0.1.

## Start, stop, inspect

| Task | Command |
|---|---|
| Build everything | `make setup` (re-run after the sibling checkout or the scenario changes) |
| Start | `make up` — prints the URL and the generated login code |
| Status | `make status` — flagship processes and each component daemon's health |
| Stop (keeps all state) | `make down` |
| Wipe fixture state | `make reset-fixture` (asks for confirmation; only ever touches the `iatp_fixture` database and `.run/india-demo-v1/`) |
| Logs | `.run/logs/{coordinator,worker,orchestrator,bff}.log`; component daemons: `.run/india-demo-v1/<component>/daemon.log` |
| Secrets | `.run/secrets.env` (0600). Delete it and run `make up` to rotate all four; existing sessions and unconsumed approvals become invalid. |

`TRADING_INDIA_ROOT` points at the Trading-India checkout (default: the parent directory). `IATP_PYTHON` names a Python ≥ 3.12 if none is auto-detected.

### PostgreSQL refuses the password

The database volume (`iatp_iatp-pg`) keeps the password it was created with, and `make up` generates `.run/secrets.env` once per checkout. A second checkout on the same machine, or a deleted `.run/`, therefore produces `password authentication failed`. Either copy the original `.run/secrets.env` into this checkout, or discard the fixture database and start clean with `docker compose down -v` (this deletes the fixture volume only).

## The scenario clock

The clock moves only when market events are applied or an operator advances it: Overview → Fixture clock, or `POST /api/v1/fixture/advance {"events": n}` / `{"seconds": n}`. The scenario's quote stream is 90 seconds long. Once it is consumed, quotes age and previews are rejected as stale; start over with `make down && make reset-fixture && make up`. Set `"autopump": true` in `configs/fixture.json` to replay the stream at wall-clock speed after start.

## Kill switch

- **Activate:** Operations → Kill switch (operator role, reason required), or `POST /api/v1/controls/kill-switch {"active": true, "reason": "..."}` with an `Idempotency-Key`.
- **Effect:** new proposals, approvals and submissions are refused; queued orders are not dispatched (their outbox job is parked as `blocked`); working orders are untouched and can still be cancelled.
- **Durability:** stored in PostgreSQL and mirrored to the compliance engine's own persisted switch. It survives `make down` / `make up`.
- **Clear:** same control with `active: false`. Clearing requires the compliance engine to accept the change; if it is unreachable the switch stays on. Parked jobs return to the queue; a job whose command deadline has passed is rejected and its reservation released.

## An order is UNKNOWN

`UNKNOWN` means a side effect may have happened and its outcome was not observed (timeout, component down, restart mid-dispatch).

1. Do nothing to the order. The reservation is kept deliberately and nothing is resent on a timer.
2. Check the matcher: `make status`. If `paper-trading-platform` is down, start it: `python3 adapters/paper-trading-platform/adapter.py start <<< '{}'` (it rebuilds its state by replaying its journal and fails loudly if a replayed response differs from the recorded one).
3. The coordinator's reconcile loop (every 3 s) then resolves the order from the matcher's state: held → `SUBMITTED` and fills applied; not held and the command still valid → one re-dispatch under the same idempotency keys; not held and expired → `REJECTED`, reservation released.
4. An `UNKNOWN` order cannot be cancelled until its state is established.

## Reconciliation cases

Operations → Exceptions. Cases are append-only evidence:

| Category | Meaning | Action |
|---|---|---|
| `UNAUTHORISED_FILL` (critical) | The matcher holds an execution for an order the coordinator never authorised: something wrote to the matcher directly. | Activate the kill switch, find the process, review. The fill was not applied to any flagship order. |
| `INVALID_FILL` / `FILL_AFTER_CANCEL` (critical) | An execution contradicts the order (overfill, wrong side, beyond the limit, after close). | The order is `UNKNOWN`; compare OMS, gateway and matcher records. |
| `LIFECYCLE_MIRROR_MISMATCH` (warning) | The OMS or gateway record of an execution could not be written or disagrees. | The economic effect is already recorded from the matcher; reconcile the mirror. |
| `FEE_ROUNDING_DIFF`, `UNMATCHED_TRADE`, … | Breaks from trade-settlement-reconciliation between fills and the (synthetic) statement. | Review and add a disposition; nothing is corrected automatically. |

A ledger imbalance cannot be stored: the projection refuses an unbalanced matcher transaction, fills stop being applied, and the error appears in the coordinator log. Fix the matcher's ledger with a compensating entry there.

## Backup and restore (fixture)

The durable state is the PostgreSQL volume `iatp_iatp-pg` plus `.run/india-demo-v1/` (component journals: OMS SQLite, gateway journal, paper write-ahead journal, compliance state, auth gateway state, gate state). They must be captured together, with the stack stopped:

```bash
make down
docker compose up -d --wait
docker compose exec -T postgres pg_dump -U iatp -Fc iatp_fixture > backup/iatp_fixture.dump
tar -czf backup/run-state.tgz .run/india-demo-v1
```

Restore: `make down`, `make reset-fixture`, restore the dump with `pg_restore -U iatp -d postgres --create --exit-on-error`, unpack the tarball into `.run/`, `make up`. After start, Overview must show ledger imbalance ₹0.00 and no unknown orders, and `GET /api/v1/audit/{correlation_id}` for a known order must report `chain_verified: true`.

`make restore-drill` performs exactly this on the real stack and checks it: it runs the cash workflow, backs up, destroys the fixture state, restores, compares every flagship table with its pre-backup content, restarts, compares what the API reports, verifies the audit chain and the ledger, and previews a new order against the restored state. The result is `reports/restore-drill.json`.

Not covered by the drill: `.run/secrets.env` is left in place rather than restored (a real restore needs the same approval and service keys, or stored approvals and signatures do not verify); point-in-time recovery; off-host copies.

A restart without restore is exercised by `make demo-faults` (step 3).

## Retention and deletion

Fixture data is synthetic and can be deleted at will (`make reset-fixture`). Revoking a connection (Connections → Revoke consent) takes effect immediately for reads, previews, approvals and dispatch, removes the account from portfolio analysis, and revokes the auth gateway handle. Stored snapshots of a revoked account remain in the fixture database until reset; a non-fixture mode would need a verified retention policy first (see `docs/data_rights.md`).

## Adding or changing a component

1. Change or add `adapters/<component>/` following `docs/adapter_authoring.md`.
2. `make down`, then `python3 scripts/integration_test.py <component>`.
3. `make report` regenerates `component-lock.json` and the integration matrix from the recorded evidence. A component whose evidence is for another tree or scenario hash drops to `MOCK_ONLY` automatically.
