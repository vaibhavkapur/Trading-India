# Adapter contract

An adapter is the only code that knows a sibling component's native interface. The coordinator, BFF, orchestrator and worker call adapters; they never call a sibling directly and never parse a native payload.

Reference implementation: `adapters/instrument-master-service/` (read it before writing another).

## Layout

```
adapters/<component>/
  adapter.json      descriptor (strict; see internal/registry.Descriptor)
  adapter.py        Python 3.9, standard library only; uses adapters/_lib/iatp_adapter.py
  test_adapter.py   ContractTest, ScenarioTest, ErrorPathTest (unittest, AdapterTestCase)
  ...               any helper files the adapter owns (shims, patches, driver scripts)
```

`adapter.py` itself always runs on the system `python3` (3.9, stdlib only). When the component needs another interpreter or third-party packages, the adapter builds an isolated environment under `.build/<component>/` and runs a driver there as a subprocess.

## Invocation

```
python3 adapters/<component>/adapter.py <op>     # request JSON object on stdin
```

Exactly one JSON envelope is printed on stdout:

```json
{"ok": true,  "component": "...", "op": "...", "result": {...}, "evidence": {"component_revision": "...", "native_schemas": [...], "scenario_id": "...", "input_hash": "sha256:...", "output_hash": "sha256:..."}}
{"ok": false, "component": "...", "op": "...", "error": {"code": "...", "message": "...", "native": ...}}
```

A long-lived form, `python3 adapters/<component>/adapter.py worker`, reads one `{"op": ..., "request": {...}}` object per stdin line and prints one envelope per line until EOF. It is the same dispatcher: same ops, envelopes, hashes and error codes. `build`, `project`, `start` and `stop` are refused there and always run as their own process. An op must therefore not depend on being alone in its process: no module-level cache of projected state, nothing printed to stdout. `make integration-test` runs every adapter both ways and compares.

- Domain errors exit 0 with `ok:false`. Callers parse the envelope; exit status alone is never success.
- Error codes: `INVALID_INPUT NOT_FOUND AMBIGUOUS DENIED UNAVAILABLE UNSUPPORTED STALE CONFLICT NOT_BUILT NATIVE_ERROR CONTRACT_MISMATCH INTERNAL`.
- A native error is mapped to one of these codes **and** preserved under `error.native` (native code, status, message). Never swallow or relabel a native failure as success.
- Requests and results are canonical JSON (`platform.canon/v1`): integers and strings only, no floats. A native float (a Greek, a ratio, a return) is carried as a decimal **string** exactly as the component printed it, under a field whose name states the unit.
- Money in results is integer paise (`*_paise`) or a 4-place decimal rupee string (`*_micro_inr`); convert with `lib.inr_to_paise`, `lib.paise_to_inr`, `lib.inr_to_micro_str`. Quantities are units, never lots; if the component speaks lots, convert with the explicit lot size and say so.
- Unknown stays `null`. Never substitute zero, never invent a sequence number, timestamp, cost basis or name.

## Required ops (every adapter)

| op | meaning |
|---|---|
| `contract_version` | provided by `lib.main` |
| `build` | Copy the sibling source into `.build/<component>/src` (`lib.copy_source`) and build it there (`lib.go_build`, `lib.make_venv`). **Never write inside the sibling checkout.** Idempotent. |
| `project` | Translate the shared scenario (`lib.Scenario()`) into the component's native inputs under `lib.run_dir(name)`, and write `projection.json` there with the id mapping and the sha256 of every generated file. Idempotent. If the component embeds fixtures at compile time, `build` performs the projection and `project` verifies it. |
| `health` | `{status: "ok"|"degraded", native}` from a real native call |
| `capabilities` | `{reads: [...], writes: [...], native}`; `writes` lists only simulated/paper effects |
| `selftest` | one cheap deterministic end-to-end call |

Long-lived native servers additionally expose `start` and `stop` (`lib.start_daemon` / `lib.stop_daemon`), bind `127.0.0.1` on the port from `configs/ports.json` (`lib.port(name)`), and every other op fails with `UNAVAILABLE` when the daemon is down rather than starting it implicitly.

## Rules

1. Mode is `fixture` (or `paper`). `lib.main` refuses anything else. Never set a component into `sandbox`, `live_read_only` or any mode that can reach a network host. `lib.http_json` only talks to loopback.
2. Never call a native path that dispatches, executes or self-approves outside the single authorised path (listed per component in `adapter.json` → `disabled_native_paths`). Tests must prove at least one such path is not reachable through the adapter.
3. Scenario time is virtual. Ops take the instant they are evaluated at (`as_of`, UTC `Z`) in the request. For a component that only reads the wall clock, translate with `lib.ClockMap` and include `clock.evidence()` in `_evidence`.
4. Identity mapping (listing ids, account refs, instrument ids) is explicit and recorded in `projection.json`. Reject a native id that is not in the mapping (`CONTRACT_MISMATCH`).
5. Check the native schema/version marker on every response the adapter parses and fail with `CONTRACT_MISMATCH` when it is not the one the adapter was written for.
6. Canonical documents returned by an op are validated with `lib.validate(schema_version, doc)` before returning.
7. Child processes get `lib.clean_env()`: no inherited credentials.
8. Anything the adapter cannot do honestly is listed under `known_gaps` in `adapter.json`. If the component cannot be integrated at all, set `blocked_reason` instead of faking an op.

## Tests

`test_adapter.py` defines three `AdapterTestCase` classes; `scripts/integration_test.py <component>` runs `build`, `project`, then the classes, against the real component, and records `reports/integration/<component>.json`. The registry marks a component `INTEGRATED` only from that record.

- `ContractTest` — the op results have the documented shape, canonical documents validate, units are exact.
- `ScenarioTest` — results over the shared scenario equal values derived from the scenario files (and, where the component computes something, a value worked out independently in the test). Covers the scenario edge cases that belong to the component.
- `ErrorPathTest` — native errors surface with their native code, invalid requests are rejected, non-fixture mode is refused, disabled native paths are unreachable.

Tests assert on values, not on "returned something". A test that would pass against a stub is not a test.

## Scenario quick reference (`fixtures/scenarios/india-demo-v1/`)

- Market date `2026-11-27`, virtual clock starts `2026-11-27T03:45:00Z` (09:15 IST).
- Listing ids: `fixture:<NSE|BSE>:CASH:<series>:<symbol>`. Execution catalog: FIXCO only (`fixture:NSE:CASH:EQ:FIXCO` tick 5 lot 1; `fixture:BSE:CASH:A:FIXCO` tick 10 lot 5), matching the OMS/gateway compiled-in catalog ids `NSE:CASH:FIXCO` / `BSE:CASH:FIXCO`.
- Accounts: `acct_zerodha_main`, `acct_upstox_main` (paper orders allowed), `acct_groww_main`, `acct_dhan_main` (read only), `acct_groww_closed` (revoked), `acct_other_zerodha` (workspace `ws_other`).
- `quotes.jsonl`: `platform.event/v1` stream, 90 s, four broker sources, with a gap, a missing ask, a delayed source and a duplicate (see `faults.json`).
- `policy.json`: fixture risk thresholds, rate windows and fee schedules.
- `research.json`, `options_chain.json`, `generated/*.csv` (5-year daily history, fundamentals, borrow): research datasets with their own as-of.

## P0 op contracts consumed by the coordinator

Field names below are the contract. `…` means additional native evidence under a `native` key is welcome.

### broker-authentication-gateway (`start`, `stop`)
- `project` → registers every scenario account, installs a fixture session, grants one read handle per account for consumer `flagship.read` with read scopes only (never `orders.write`); the revoked scenario grant is created then revoked. Result: `{accounts: [{account_ref, native_account_id, handle_id, status}]}`.
- `check_access {account_ref, capability}` where capability ∈ `holdings.read positions.read funds.read quotes.read` → `{allowed: bool, code: string|null, scope, native}` from the native handle check. `orders.paper` is not a broker capability and is not asked of this component.
- `revoke {account_ref, reason}` → `{revoked: true, handles_revoked, native}`; afterwards `check_access` returns `allowed:false, code:"AUTH_REVOKED"`.
- `inventory {account_ref}` → `{capabilities: [{name, status, evidence}], warnings, native}`.

### market-data-aggregator
- `events {after: int, limit: int}` → `{events: [platform.event/v1 quote.observed | quote.gap], next: int, end: bool}`; cursor is a dense index into the native normalised stream; `source.component` is `market-data-aggregator`, `source.native_schema` is the native schema string.
- `snapshot {listing_id, as_of}` → `{snapshot: MarketSnapshot/v1}` built only from native events with `received_at <= as_of`: one quote per broker source (latest), `age_ms = as_of - source_time` (null when source time unknown), `quality`: `fresh` (age ≤ 5000 ms and both sides), `missing_side`, `stale`, `gap` (source currently disconnected), `unknown`.
- `health {as_of}` → per-source feed health and gaps.

### tick-data-replay-engine
- `project` → records the scenario quote stream as a native recording and verifies it with the stock `replay verify`.
- `replay {axis: "event_ts"|"receive_ts", pause_after?: int, resume?: cursor, faults?: [{kind: "drop"|"delay"|"duplicate"|"disconnect_gap", ordinal: int, delay_ms?: int}]}` → `{items: [{delivery_seq, virtual_clock_ts, injected_fault, event: platform.event/v1 | null, gap: {...} | null}], cursor, metrics}`; always the virtual clock.

### multi-broker-mcp-gateway
- `list_tools` → `{tools: [{name, read_only: true}]}` straight from MCP `tools/list`.
- `call_tool {tool: "get_holdings"|"get_funds"|"get_positions"|"get_quotes", account_refs: [...], max_age_seconds?: int}` → `{partial: bool, results: [{account_ref, broker, as_of, rows, error}]}` with money converted to paise and instrument ids mapped to listing ids.
- `portfolio {account_ref}` → `{snapshot: PortfolioSnapshot/v1}` composed from the holdings, funds and positions tools; a tool the grant does not cover leaves that part out and lists it in `coverage.missing` with `coverage.complete=false`.

### smart-order-router
- `route {as_of, order: {account_refs: [...], side, quantity, limit_paise, security: {isin, symbol}}, snapshots: [MarketSnapshot/v1], funds: [{account_ref, broker, available_paise}]}` → `{status: "ROUTED"|"NO_ROUTE", selected: {broker, exchange, listing_id, account_ref} | null, ranked: [{broker, exchange, listing_id, eligible, score_evidence, reasons: [...]}], rationale: [...], native}`. Decision only; the native `/v1/execute` is never called.

### sebi-algo-compliance-engine (`start`, `stop`)
- `evaluate {as_of, order: {order_ref, account_ref, broker, listing_id, exchange, side, quantity, limit_paise, order_type, product}, quote_observed_at, grant: AccountGrant/v1}` → `{decision: "ALLOW"|"DENY", reasons: [{code, message}], policy_version_id, policy_digest, rate: {reserved: bool, window evidence}, native}`; always `dispatch:false`.
- `kill_switch {active: bool, reason, actor}` → `{active, changed_at, native}`; `kill_switch_status` → `{active, native}`. State is persisted by the component and survives `stop`/`start`.

### cross-broker-portfolio-risk
- `assess {as_of, portfolios: [PortfolioSnapshot/v1], prices: [{listing_id, last_paise, as_of}], sectors: {isin: sector}, hypothetical_order?: {account_ref, listing_id, side, quantity, limit_paise}}` → `{status: "COMPLETE"|"PARTIAL", pre: {gross_exposure_paise, by_security: [...], limits: [{name, state: "OK"|"BREACH"|"INDETERMINATE", …}]}, post: {...} | null, new_breaches: [...], coverage: {complete, missing: [...]}, native}`. `INDETERMINATE` is reported as is; the coordinator fails closed on it.

### trading-tax-cost-engine
- `estimate {broker, exchange, side, quantity, price_paise, trade_date}` → `{total_paise, components: [{name, amount_micro_inr}], schedule_id, schedule_effective_date, fee_schedules_sha256, is_estimate: true, native}` using a fee schedule file projected from `policy.json` (`fees.schedules`).

### agentic-trading-platform (gate daemon: `start`, `stop`)
- `plan {text, selections?: {listing_id?, product?}, as_of}` → `{status: "PROPOSED"|"NEEDS_CLARIFICATION"|"REFUSED"|"NO_ACTION", intent: TradeIntent/v1 | null, clarification: {field, code, question, options} | null, native}` from the component's deterministic planner.
- `gate_propose {as_of, terms: OrderProposal.terms, canonical_terms_hash}` → `{native_proposal_id, native_terms_hash, native_status, checks: [...], expires_at}`: registers the same economic terms with the Go gate.
- `gate_approve {native_proposal_id, native_terms_hash, approver_id, decision: "approve"|"reject"}` → `{approval_id, decision, expires_at, single_use_token_sha256, native}`. The raw one-time token is never returned; its hash is evidence. The native `/v1/executions` is never called.

### trading-terminal
- `preview {as_of, ticket: {account_ref, listing_id, side, quantity, limit_paise, product}}` → `{eligible: bool, charges_paise, checks: [{name, state, detail}], preview_id, native}` (an independent second opinion recorded on the proposal; the terminal's own approve/submit endpoints are never called).
- `assets` → `{files: [{name, path, sha256}]}` for the reusable static assets (stylesheet, INR formatter, contract types).

### order-management-system (`start`, `stop`)
- `place {order_id, request_id, listing_id, broker, side, quantity, limit_paise}` → `{order: {...native order...}, event: OrderEvent/v1}`; idempotent on `(order_id, request_id)`; same key with a different body → `CONFLICT`.
- `cancel {order_id, request_id, expected_version}` → same shape.
- `evidence {order_id, event_id, sequence, observed_at, state, cumulative_quantity, fill?: {fill_id, quantity, price_paise}}` → `{event: OrderEvent/v1, reconciliation_reason: string|null}`.
- `get_order {order_id}` → `{event: OrderEvent/v1, native}`; `outbox {}` → `{jobs: [...]}`; `verify {}` → `{ok: bool, native}`.
- Native states map to canonical `order_state` with `native_state` preserved: PENDING→QUEUED, OPEN→SUBMITTED, PARTIAL→PARTIALLY_FILLED, COMPLETE→FILLED, CANCELED→CANCELLED, REJECTED→REJECTED, UNKNOWN→UNKNOWN.

### multi-broker-trading-gateway (`start`, `stop`)
- `dispatch {client_id, listing_id, broker, side, quantity, limit_paise}` → `{order_id, broker_order_id, state, cursor, native}`; idempotent on `client_id`.
- `report {order_id, broker_order_id, state, filled_quantity, as_of}` → `{accepted: bool, cursor, native}` (`accepted` is determined by the cursor advancing).
- `cancel {client_id, order_id}`; `events {after}` → `{events: [...], next}`.

### paper-trading-platform (`start`, `stop`)
- `submit {client_order_id, account_ref, listing_id, side, quantity, limit_paise, as_of}` → `{paper_order_id, status, native}`.
- `quote {as_of, quote_id, listing_id, source, bid_paise, ask_paise, bid_qty, ask_qty, last_paise}` → `{fills: [Fill/v1 without order_id mapping… see below], stale: bool}`.
- `cancel {paper_order_id, as_of}` → `{status, remaining_quantity, native}`.
- `state {}` → `{accounts: [{account_ref, cash_paise, reserved_paise}], positions: [...], ledger_entries: [LedgerEntry/v1], orders: [...], fills: [...]}`.
- The adapter makes every mutating op idempotent (the component is not): it journals each accepted command under `run_dir` keyed by `client_order_id` / `quote_id` and returns the recorded result on a repeat. `start` rebuilds the in-memory component by replaying that journal, so a restart reproduces the same orders, fills and ledger.
- Fills are returned as `{execution_id, client_order_id, paper_order_id, listing_id, account_ref, side, quantity, price_paise, executed_at}`; the coordinator attaches its own `order_id` and builds `Fill/v1`.

## Research adapters (P1/P2)

Each exposes one or more job ops named in `adapter.json`. A job op takes typed parameters, runs the component as a bounded subprocess over a projection of the shared scenario, and returns

```json
{"result": {...component output, canonicalised...},
 "manifest": {"component": "...", "data_manifest_hash": "sha256:...", "seed": 42, "native_schema": "...", "result_hash": "sha256:...", "temporal_splits": [...]},
 "limitations": ["..."], "research_only": true}
```

`data_manifest_hash` is the hash of the projected inputs, `result_hash` the canonical hash of `result`. Two runs with the same parameters must return the same `result_hash` (exclude wall-clock fields the component emits, and say which). Research output is never an order: no research adapter has an op that creates, approves or dispatches anything.
