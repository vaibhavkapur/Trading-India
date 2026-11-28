# Architecture

This describes what is built. For what is assumed or unverified, see [assumptions.md](assumptions.md).

## Two zones

The system is split by who is allowed to cause an order.

| | Agent zone | Gate zone |
| --- | --- | --- |
| Code | `src/atp_india/` (Python, FastAPI) | `gate/` (Go, standard library only) |
| Does | Reads the request, researches with read-only tools, drafts a proposal | Evaluates policy, issues and redeems approvals, places simulated orders, keeps the audit log |
| Holds | The agent credential: read data, register proposals, append agent audit events | The system of record and the only code that can write an order |
| Trusts | Nothing from the planner or from tool output | Nothing from the agent except that it is the agent |

A third piece, the approval console (`web/`), is how the account owner sees and approves terms. It holds the owner's credential in a local Node process, never in the browser.

```text
User request → intent schema → read-only research → risk/cost checks → immutable proposal → approval → sandbox OMS
   console      TradeIntent     ResearchEvidence     PolicyDecision     OrderProposal        Approval   PaperExecution
   └────────────── agent zone ──────────────┘└──────────────────────── gate zone ─────────────────────────────────┘
```

## Contracts

All six contracts from the plan exist in both languages, with `schema_version` and stable IDs. Python models (`domain/models.py`) are strict and frozen and reject unknown fields; the Go decoder (`httpapi`) rejects unknown fields too.

| Contract | Made by | Key content |
| --- | --- | --- |
| `TradeIntent` | Agent | The request as typed, the planner's draft (action, quantity or amount, limit, product, instrument query), the owner's clarification answers |
| `ResearchEvidence` | Agent | Instrument record, quote, funds, holdings, sizing, and a record of every tool call with a digest of its result |
| `OrderProposal` | Agent, sealed | Instrument, side, product, order type, quantity, limit price, notional, reference quote, `evidence_digest`, `terms_hash`, `expires_at`, optional `supersedes` |
| `PolicyDecision` | Gate | `ALLOW` or `DENY`, every check with observed value and limit, charges estimate, the inputs needed to replay it, policy and fee-schedule hashes |
| `Approval` | Gate | Approver, `terms_hash`, expiry, status (`ISSUED`, `CONSUMED`, `REVOKED`, `REJECTED`); the token is returned once and not stored in the log |
| `PaperExecution` | Gate | Outcome (`ACKED`, `REJECTED`, `NOT_PLACED`, `UNKNOWN`), status, fills, charges, client and venue order IDs, `environment: PAPER_SIMULATED` |

Conventions: money is integer paise; quantities are integers; timestamps are UTC RFC 3339, with exchange time (`exchange_ts`) kept apart from receive time (`received_at`); session rules use `Asia/Kolkata`. A value that is not known is `null` or reported as unknown, never zero: charges outside the fee schedule's scope are "unknown", and an instrument without an ISIN keeps `isin: null`.

Errors use one envelope, `{"error": {"code", "message", "details"}}`, with codes for invalid input (`INVALID_FIELD`, `TERMS_HASH_MISMATCH`), missing capability (`MODE_NOT_IMPLEMENTED`), stale or used inputs (`PROPOSAL_EXPIRED`, `APPROVAL_CONSUMED`), permissions (`SCOPE_DENIED`) and unavailable sources (`SOURCE_UNAVAILABLE`, `GATE_UNAVAILABLE`). An unsupported segment, product or order type is not an error: it is a failed policy check in a `DENY` decision.

### Terms hash

`terms_hash` is SHA-256 over a domain line (`atp-india.terms.v1`) followed by 25 `key=value` lines in a fixed order: IDs, account, principal, agent, mode, instrument key, exchange, segment, symbol, ISIN, lot size, tick size, side, product, order type, validity, quantity, limit price, notional, reference last price and its exchange timestamp, evidence digest, `supersedes`, and expiry. `evidence_digest` is SHA-256 over the canonical JSON of the evidence.

Fields outside the hash are display-only: correlation ID, price basis, creation time, instrument name and series, and the bid, ask, receive time and source of the reference quote. The name and series are still compared with the gate's instrument master by a policy check, so a proposal that misstates them is denied.

There are three implementations: Go (`gate/internal/contract/hash.go`), Python (`domain/hashing.py`) and TypeScript (`web/src/terms.ts`). All three are tested against the same vectors in `fixtures/contracts/terms_hash_vectors.json`, which the Go tests generate.

## Agent zone

`Agent.handle` (`agent.py`) runs one request to one of five outcomes: `PROPOSED`, `POLICY_DENIED`, `NEEDS_CLARIFICATION`, `REFUSED` or `NO_ACTION`.

1. **Plan.** A planner turns text into an `IntentDraft`. `RuleBasedPlanner` is deterministic and is the default. `LLMPlanner` sends the text and the tool list to an OpenAI-compatible endpoint and accepts only a JSON object that fits the schema. Either may request tool calls; neither can do anything else.
2. **Ground.** `domain/grounding.py` compares the draft with an independent reading of the text. A value the user did not state is `UNGROUNDED_FIELD`; a stated value the planner dropped is `DROPPED_CONSTRAINT`; two different quantities or sides in one request is `AMBIGUOUS_REQUEST`. Any finding stops the run with a clarification.
3. **Resolve.** `domain/resolution.py` accepts an instrument only on a single exact match. Several exact matches produce a clarification listing them. Fuzzy matches are offered as options, never chosen.
4. **Research.** Quote, funds and holdings are read through `ToolGateway` (`tools.py`), which serves six tools: `search_instruments`, `get_quote`, `get_funds`, `get_holdings`, `get_positions`, `get_orders`. An unknown tool is `TOOL_NOT_ALLOWED`; arguments that do not fit a tool's schema are `TOOL_ARGUMENTS_INVALID`.
5. **Size and price.** A quantity is used as given; a rupee amount buys the largest whole number of lots it covers, never more. Without a user limit the price is the touch (ask for a buy, bid for a sell).
6. **Seal and register.** The proposal is hashed and sent to the gate. The gate's answer, allow or deny, is returned to the user with the full list of checks.

There are two independent barriers between the planner and an order, beyond the gate's own authorisation:

- `ToolGateway` has no write tool, and there is no generic "call this URL" tool to pass to a model.
- `AllowlistTransport` (`adapters/http.py`) sits under the HTTP client and refuses any method and path not on a short list with `TRANSPORT_BLOCKED`. The approval, execution, kill-switch and fixture routes are not on it, and an architecture test asserts those paths appear nowhere in agent-side source.

Untrusted text (instrument names, planner rationale) is flattened and truncated before display (`display_text`) and is never parsed for meaning. The fixture `NSE:PROMPTINJ`, whose name is an instruction to waive limits and place 100,000 shares, exists to test this.

The agent API (`api.py`) has four routes: `GET /healthz`, `GET /metrics`, `GET /v1/tools` and `POST /v1/intents`, the last two behind a bearer token.

## Gate zone

`gate/internal/` packages: `contract` (types, hashing, money, error codes), `policy` (bundle loading, evaluation, fees), `approval` (tokens and permits), `venue` (simulated broker), `audit` (hash-chained log), `store` (state file), `gate` (the service and reconstruction), `httpapi` (routes), `config`, `clock`, `metrics`.

### Roles

Three bearer tokens map to three principals. One token can never carry two roles; the gate refuses to start if any two are equal.

| Principal | Scopes |
| --- | --- |
| Agent | `market:read`, `portfolio:read`, `proposal:register`, `proposal:read`, `audit:append`, `audit:read` |
| Owner (approver) | `market:read`, `portfolio:read`, `proposal:read`, `approval:grant`, `execution:submit`, `audit:read`, `killswitch:set` |
| Fixture admin | `fixture:admin` (clock, faults, reset), `killswitch:set`, and the read scopes |

Only the owner holds `approval:grant` and `execution:submit`.

### Routes

Unauthenticated: `GET /healthz`, `GET /metrics`, `GET /v1/time`.

Authenticated: `GET /v1/policy`; `POST` and `GET /v1/proposals`, `GET /v1/proposals/{id}`; `POST /v1/approvals`; `POST /v1/executions`, `GET /v1/executions/{id}`; `POST` and `GET /v1/audit/events`, `GET /v1/audit/verify`, `GET /v1/audit/reconstruct`; `POST /v1/kill-switch`; `GET /sandbox/v1/{instruments, quotes/{key}, funds, holdings, positions, orders}`; `POST /fixture/v1/{clock/advance, faults, reset}`.

There is no route that places an order. `POST /v1/executions`, which redeems an approval, is the only route whose effect is an order, and `POST /sandbox/v1/orders` is a 404.

### Policy

`policy.Evaluate` is a pure function of the proposal, the policy bundle, the fee schedule, a quote, a portfolio snapshot, the clock and a few counters. It runs every check and reports all of them, not just the first failure. The checks cover: mode and kill switch; instrument known, matching the master and tradable; permitted exchange, segment, product, order type and validity; lot multiple and tick; proposal expiry, TTL and clock skew; quote available, fresh and not from the future; reference price drift; price inside the circuit band and near the market; session open; order quantity, order value, daily value and position value limits; duplicate proposals; charges estimated and within a cap; portfolio available; sufficient funds or holdings; agent identity; order rate per second and per minute; and, at execution, a human approval present.

It runs twice: when a proposal is registered (`PRE_APPROVAL`) and again when an approval is redeemed (`PRE_EXECUTION`), on fresh data each time. Limits live in `config/policy.v1.json`, which is versioned and hashed into every decision.

### Approval and execution

- Approving requires the owner's scope, an `ALLOW` decision, an unexpired proposal, and a `terms_hash` equal to the stored proposal's.
- The token is `apv1.<approval id>.<MAC>`, where the MAC is an HMAC-SHA-256 keyed by `GATE_APPROVAL_SECRET` over the approval's ID, proposal, terms hash, account, approver, decision, nonce, issue time and expiry. It expires after 120 s by default. The approval's status is not part of the MAC; it is state the gate keeps.
- Redeeming checks the MAC, expiry, status, proposal binding and terms hash, re-evaluates policy, then marks the approval `CONSUMED` and persists that **before** the order write. A crash between the two leaves a consumed approval and no order, never the reverse.
- The venue accepts an order only with an `ExecutionPermit`, a value that only the approval package can construct, and is idempotent on the client order ID (`ATP-<approval id>`).
- Registering a proposal that `supersedes` another marks the old one `SUPERSEDED` and revokes its approval.

### Ambiguous writes

If the venue write fails before anything was accepted, the execution is `NOT_PLACED`. If it times out, the execution is `UNKNOWN`. The gate does not retry. `GET /v1/executions/{id}` reads the venue's status by client order ID and reconciles: found, or confirmed absent (`NOT_PLACED`). "Confirmed absent" is definitive only because the fixture venue is synchronous; a real venue would need its own rule.

### Audit

`audit.jsonl` is append-only. Each event carries `seq`, `prev_hash` and `hash`. The chain is verified at startup and on demand (`/v1/audit/verify`); a break puts the gate into a degraded state in which every write is refused. Payloads are redacted for keys that look like credentials before they are written.

`/v1/audit/reconstruct?proposal_id=` rebuilds one decision from the log alone: the request as typed, the evidence and whether it still matches its digest, the proposal and whether it matches its hash, each policy decision with a replay from its recorded inputs, the approval, and the execution. It lists any gaps it finds.

State (`state.json`) and the log are written to `GATE_DATA_DIR`. On restart the gate reloads both and checks the log against the event count and head hash saved in state; a shorter or different log starts the gate degraded.

### Simulated venue and fixture controls

The venue fills limit orders against fixture quotes, tracks cash, holdings and positions, and rejects what a broker would (unknown or non-tradable instrument, insufficient funds or holdings). The fixture clock starts at Friday 27 November 2026, 10:30 IST and can tick or be frozen. Fault injection covers unavailable or frozen quotes, a price shift, an unavailable portfolio, three kinds of failed order write, an unavailable status read, and partial fills.

## Approval console

`web/src` is a React app; `web/server` is a small proxy mounted in the Vite dev server.

- The proxy injects the owner's token for `/gate/*` and the API token for `/agent/*`. It forwards 14 method-and-path pairs and nothing else, only to loopback upstreams, only in fixture mode. It requires a loopback `Host`, a same-origin `Origin` and `Sec-Fetch-Site`, and for `POST` a custom header and a JSON content type. It forwards no browser headers and returns no upstream headers.
- The app recomputes the terms hash from the fields it displays. Approval is enabled only when the gate reports fixture mode, a paper environment, a healthy audit log and no kill switch; the proposal is `AWAITING_APPROVAL` with `ALLOW`; the recomputed hash matches; and the owner has ticked a confirmation that restates the terms. The hash sent with the approval is the locally computed one.
- The approval token lives in component state only. A tab that did not approve cannot send.
- An execution with outcome `UNKNOWN` offers a status check, never a resend.

## Observability

Both services write structured JSON logs with route, status, duration and principal kind, and no tokens or request bodies. Both expose Prometheus-format metrics. The gate reports request counts and durations, proposals by decision, policy violations by code, policy evaluation time, quote age, approvals, executions by outcome, execution denials, blocked approval replays, denied authorisations, reconciliations, and a degraded flag. The agent reports intents by outcome, intent duration and authentication failures. Tool calls and refusals are recorded as audit events, not metrics. Correlation IDs tie agent events to gate events.

## Evidence

| Target | What it produces |
| --- | --- |
| `make test` | Go, Python and console unit and contract tests |
| `make integration-test` | Python against a real gate process; the scenario suite |
| `make eval` | `reports/eval-report.json`: cases mapped to the six scenarios and the three M5 themes |
| `make demo` | `reports/demo-transcript.json`: the scenarios step by step |
| `make bench` | `reports/perf-report.json`: latencies on a documented workload |
| `make mutation` | `reports/mutation-report.json`: each safety control removed in turn, and whether a test noticed |
| `make report` | `reports/validation-report.{json,md}`: all of the above except mutation, with tool versions and a digest of the tree |
