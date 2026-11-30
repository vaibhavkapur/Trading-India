# ADR-004 — One approval authority, one OMS, one dispatch adapter, one fill authority

**Status:** accepted (revised after the M0 source audit)

## Context

Five sibling projects each contain a complete, competing order path:

| Component | What it does on its own |
|---|---|
| agentic-trading-platform (#9) | Go gate approves a proposal and then executes it on its own in-process fixture venue (`/v1/executions`, hardwired). |
| trading-terminal (#6) | Previews, approves with its own HMAC receipt and submits to its own in-memory paper executor. |
| order-management-system (#4) | Journals commands; an in-process worker fabricates the broker acknowledgement about 350 ms later. The outbox cannot be claimed from outside. |
| multi-broker-trading-gateway (#1) | A compiled-in synthetic adapter acknowledges every order immediately. Reports carry no price and no execution id. |
| smart-order-router (#2), sebi-algo-compliance-engine (#28) | Each has a standalone execute/dispatch endpoint. |
| paper-trading-platform (#19) | Matcher and double-entry ledger; no idempotency by execution id and no restart recovery. |

Chaining these as they are would produce several fills and several ledgers for one order.

## Decision

Exactly one component is the authority for each concern; every other native write path is unreachable through its adapter.

| Concern | Authority | How the others are neutralised |
|---|---|---|
| Deterministic preview, reservations, idempotency, single use of an approval, recovery | **Flagship coordinator** (Go, PostgreSQL) | — |
| Approval record | **#9 Go gate**: the coordinator registers the exact terms (`gate_propose`, with the canonical terms hash bound into the gate's hashed evidence) and the owner's approval (`gate_approve`). | `/v1/executions` is never called; the adapter has no op for it and a test asserts the gate's order list stays empty. |
| Order lifecycle journal | **#4 OMS** | Its self-acknowledgement cannot be disabled, so it is recorded honestly as `oms.internal_fixture_worker_ack`, never as broker evidence. Fills reach it only as coordinator evidence. |
| Dispatch receipt log | **#1 gateway** | Receipt evidence only (cumulative quantity). It is never the source of a fill. |
| Simulated fills, cash, positions, ledger | **#19 paper platform** | The only matcher and the only ledger. The flagship stores references and a projection. |
| Route eligibility and ranking | #2 router, decision only | `/v1/execute` has no adapter op. |
| Policy, rate gate, kill switch mirror | #28 compliance engine, `dispatch:false` hard-coded | The sandbox-network switch is never set; a test reads the daemon's environment. |
| Second-opinion preview | #6 terminal `preview` only | No approve/submit op exists; the blotter is asserted empty. |

The order of calls for one approved order is fixed:

```
outbox job → OMS place → gateway dispatch → paper submit
market quote → paper quote → fills → coordinator applies each execution once → OMS evidence + gateway report
cancel → paper cancel → apply any raced fills → OMS cancel → gateway cancel
```

## Consequences

- One approved order produces one economic effect, in one ledger. The OMS and gateway hold two further *records* of it, checked against the matcher in the end-to-end tests.
- What the siblings do not provide, the coordinator provides around them: idempotency keys, exactly-once fill application by execution id, a fenced outbox, reservation arithmetic, unknown-outcome reconciliation, and (in the paper adapter) a write-ahead journal that is replayed on restart.
- **Residual gap:** the sibling daemons have no authentication. A local process can talk to the paper matcher directly. The coordinator re-reads the matcher's state continuously, never applies a fill for an order it did not authorise, and raises a critical `UNAUTHORISED_FILL` case (end-to-end test E26). Preventing it outright needs network isolation between processes, which a local-process topology does not have.
- The gate's own policy file differs from the scenario policy (for example a 300 bps price band against the flagship's 500 bps). The stricter check wins in practice; the differences are listed by the adapter's `capabilities` op and in `docs/integration_inventory.md`.
