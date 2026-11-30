# ADR-006 — Transactional outbox, reservations, idempotency and fail-closed ambiguity

**Status:** accepted

## Decision

**One PostgreSQL transaction** consumes the approval, locks the account's balance row, re-evaluates every mutable condition, writes the order, the reservation, the signed `AuthorizedCommand/v1` and the outbox job. Independent component stores cannot take part in that transaction, so they are reached only *after* it commits, through the outbox.

| Mechanism | Rule |
|---|---|
| Idempotency | `(workspace, scope, Idempotency-Key)` with the canonical hash of the payload. Same key and payload returns the stored response (including a stored denial). Same key, different payload is `409`. The key is locked for the duration of the operation, so concurrent replays cannot both run. |
| Approval | One approval per proposal, one order per approval (both unique in the schema). The receipt is HMAC-signed over its canonical form and bound to the terms hash, grant version and policy revision. Consumption is a conditional update inside the submit transaction. |
| Reservation | BUY reserves `quantity × limit + fee ceiling`; SELL reserves units. Free cash is `projected cash − Σ open reservations`. The account row is locked `FOR UPDATE`, which serialises concurrent submissions per account. A reservation shrinks with each fill and is released only on a terminal state. |
| Outbox | A job is claimed with `FOR UPDATE SKIP LOCKED` under a lease with a fencing epoch; the claim (`dispatching`) is committed before any side effect. A worker can only complete the epoch it claimed. |
| Dispatch-time recheck | Kill switch, grant, mode, command signature and command deadline are checked again immediately before dispatch. A failed recheck rejects the order and releases the reservation; an active kill switch parks the job (`blocked`) without touching the order's state. |
| Delivery | At-least-once to idempotent receivers. Exactly-once network delivery is not claimed. |
| Uncertain outcome | A timeout or transport error after the claim marks the order `UNKNOWN`, keeps the reservation and stops. Nothing is resent or rerouted on a timer. |
| Reconciliation | The matcher's state is the only evidence used. Matcher holds the order → `SUBMITTED` and its fills are applied. Matcher is reachable and does not hold it → definitive non-acceptance: one re-dispatch under the same idempotency keys while the command is still valid, otherwise `REJECTED` and release. Matcher unreachable → nothing changes. |
| Fills | Applied exactly once by `execution_id` (primary key). A fill that would exceed the order quantity, violate the limit, or belong to an order the coordinator never authorised is not applied; a reconciliation case is opened. |
| Ledger | The paper platform owns the ledger. The projection refuses any transaction whose debits and credits differ, and no fill is applied in the same step. Corrections are compensating entries in the matcher, never edits here; the projection tables reject `UPDATE` and `DELETE`. |
| Cancel | A not-yet-dispatched order is cancelled by closing its outbox job in the same transaction. A working order moves to `CANCEL_PENDING`; it becomes `CANCELLED` only on the matcher's evidence, after any raced fills are applied. An ambiguous cancel result is `UNKNOWN`. |

## Evidence

`internal/coordinator/coordinator_test.go` runs each rule against a real PostgreSQL database with a scripted matcher that is deliberately *not* idempotent and can lose acknowledgements: E10–E20, the fencing test and the cross-mode test. `tests/e2e/test_e2e.py` repeats the main paths against the real components.

## Consequences

- If PostgreSQL is unavailable nothing can be submitted. That is intended.
- The reservation is conservative: it holds the limit price and the fee ceiling, while the matcher fills at the touch and charges its own schedule. The difference returns to free cash when the order reaches a terminal state.
- Every preview consumes one slot of the compliance engine's rate window, because that component has no dry-run evaluation. This is recorded as a known gap.
