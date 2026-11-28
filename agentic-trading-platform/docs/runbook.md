# Runbook

For running the prototype locally. It has one mode, `fixture`, and nothing here touches a broker or real money.

## Setup

```bash
make setup
```

This runs `uv sync --locked` (Python dependencies into `.venv`), `npm ci` in `web/`, and builds `bin/policy-gate`. If `uv` is not on `PATH`, it is installed into `.tooling/` inside the project. It is the only step besides `make security` that needs the network.

Check the install with `make lint test`.

## Configuration

Every setting has a working default, listed with comments in [`.env.example`](../.env.example). Nothing loads a `.env` file automatically; export variables in the shell that starts each process:

```bash
set -a; source .env; set +a
make run-gate
```

`.env` is git-ignored. Keep real values out of the repository.

**Mode.** `TRADING_MODE` defaults to `fixture`. `paper`, `sandbox` and `live_read_only` are named in the plan but not built; both services exit at startup with "not implemented" if asked for one, and with "not a supported mode" for anything else. There is no setting that enables live trading.

**Credentials.** The defaults (`dev-agent-token`, `dev-approver-token`, `dev-admin-token`, `dev-only-approval-secret`, `dev-api-token`) are public placeholders. Both services refuse to start with them unless every address involved is loopback. To bind elsewhere you must set your own; the gate also requires the three tokens to differ and to be at least 12 characters, and the approval secret to be at least 16 bytes.

| Token | Variable | Who holds it |
| --- | --- | --- |
| Agent | `GATE_AGENT_TOKEN` | The agent API only |
| Owner | `GATE_APPROVER_TOKEN` | The console proxy, or you with `curl` |
| Fixture admin | `GATE_ADMIN_TOKEN` | You, for the clock, faults and reset |
| Agent API | `ATP_API_TOKEN` | Callers of `POST /v1/intents` |

**Planner.** `ATP_PLANNER=rule` is the default. `ATP_PLANNER=llm` needs `ATP_LLM_BASE_URL` (https unless loopback), `ATP_LLM_API_KEY` and `ATP_LLM_MODEL`, and sends the request text and tool results to that endpoint. This path has not been exercised against a real model.

**Clock.** `FIXTURE_NOW` sets the fixture clock's start (default `2026-11-27T05:00:00Z`, a Friday at 10:30 IST). `FIXTURE_CLOCK=ticking` (default) lets it advance in real time; `frozen` holds it until advanced through the fixture route.

## Running

```bash
make run-gate    # 127.0.0.1:8080
make run-agent   # 127.0.0.1:8000
make run-web     # 127.0.0.1:5173
```

Health:

```bash
curl -s http://127.0.0.1:8080/healthz
curl -s http://127.0.0.1:8000/healthz
```

The gate's answer should show `"status":"ok"`, `"mode":"fixture"`, `"environment":"PAPER_SIMULATED"`, `"kill_switch":false` and `"audit":{"ok":true,...}`.

`examples/walkthrough.py` drives a full request to execution over HTTP and checks each step; see [examples/README.md](../examples/README.md).

## Routine operations

The examples use the default placeholder tokens.

**Stop all order flow (kill switch).** While on, every new proposal is denied and no approval can be redeemed, because `KILL_SWITCH_OFF` fails at both stages. The gate will still record an approval for a proposal that passed earlier, but it cannot be used until the switch is off; the console disables its approve and reject buttons meanwhile. Turning the switch on works even when the gate is degraded.

```bash
curl -s -X POST http://127.0.0.1:8080/v1/kill-switch \
  -H 'Authorization: Bearer dev-approver-token' -H 'Content-Type: application/json' \
  -d '{"active": true}'
```

Send `{"active": false}` to resume. The setting survives a restart, but a fixture reset turns it off.

**Reset the fixture world.** Restores cash, holdings, quotes, the clock and faults, turns the kill switch off, and forgets proposals, approvals and executions. The audit log is kept and the reset is recorded in it.

```bash
curl -s -X POST http://127.0.0.1:8080/fixture/v1/reset \
  -H 'Authorization: Bearer dev-admin-token' -H 'Content-Type: application/json' -d '{}'
```

**Advance the clock**, for example to see a proposal or quote go stale:

```bash
curl -s -X POST http://127.0.0.1:8080/fixture/v1/clock/advance \
  -H 'Authorization: Bearer dev-admin-token' -H 'Content-Type: application/json' -d '{"seconds": 30}'
```

**Inject a fault.** Fields: `quotes_unavailable`, `freeze_quotes`, `price_shift_bps`, `portfolio_unavailable`, `submit_fault` (`REJECT`, `UNAVAILABLE`, `TIMEOUT_BEFORE_ACCEPT`, `TIMEOUT_AFTER_ACCEPT`), `status_unavailable`, `max_fill_per_match`. Faults persist until changed or reset.

```bash
curl -s -X POST http://127.0.0.1:8080/fixture/v1/faults \
  -H 'Authorization: Bearer dev-admin-token' -H 'Content-Type: application/json' \
  -d '{"freeze_quotes": true}'
```

**Inspect a decision.**

```bash
curl -s 'http://127.0.0.1:8080/v1/audit/reconstruct?proposal_id=prp_...' -H 'Authorization: Bearer dev-approver-token'
curl -s http://127.0.0.1:8080/v1/audit/verify -H 'Authorization: Bearer dev-approver-token'
```

## Diagnosing failures

Every refusal has a code. Gate errors are `{"error":{"code","message","details"}}`; a policy denial is a normal response whose `decision.checks` lists each check with what was observed and the limit.

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| Service exits at startup naming `TRADING_MODE` | A mode other than `fixture` | Unset it or set `fixture` |
| Service exits naming placeholder credentials | Non-loopback address with default tokens | Bind to loopback or set your own tokens |
| Agent answers `GATE_UNAVAILABLE` | Gate not running, or `ATP_GATE_URL` wrong | Start the gate; check its health |
| `401 UNAUTHENTICATED` | Missing or unknown bearer token | Check which token the route needs |
| `403 SCOPE_DENIED` | Right token, wrong role, e.g. the agent token on `/v1/approvals` | Expected for the agent. Use the owner token to approve |
| Outcome `NEEDS_CLARIFICATION` | Instrument, product or quantity missing or ambiguous, or the request states something twice | Answer the question; the console sends your choice as a selection |
| Outcome `REFUSED` | Not an order this build supports, or the planner asked for something outside its tools | Read `refusal.code` and `refusal.message`; nothing was registered |
| `POLICY_DENIED` with `QUOTE_FRESH` failing | Quote older than 5 s (frozen quotes, or the clock was advanced) | Clear the fault or reset; ask again |
| `POLICY_DENIED` with `MARKET_SESSION_OPEN` failing | Fixture clock outside 09:15–15:30 IST on a weekday, or on the fixture holiday | Restart with a `FIXTURE_NOW` inside the session, or reset |
| `POLICY_DENIED` with a limit check failing | Order over a quantity, value, position or funds limit | Expected; reduce the order |
| `409 TERMS_HASH_MISMATCH` on approval | The hash sent is not the stored proposal's | Reload the proposal; approve what is shown |
| `409 PROPOSAL_EXPIRED` / `APPROVAL_EXPIRED` | Past the 300 s proposal or 120 s approval lifetime | Make the request again |
| `409 PROPOSAL_SUPERSEDED` / `APPROVAL_REVOKED` | A revised proposal replaced this one | Approve the newer proposal |
| `409 APPROVAL_CONSUMED` | The approval was already redeemed | Expected. Read the execution; do not look for a way to resend |
| `409 POLICY_DENIED` at execution | A check that passed at proposal fails now (price moved, quote stale, funds changed) | The approval is not used up by this; fix the cause or ask again |
| Execution outcome `UNKNOWN` | The order write timed out | `GET /v1/executions/{id}` reads venue status and reconciles. Never resubmit |
| Health `"status":"degraded"`, writes return `503` | Audit log failed verification, or state could not be saved | See recovery below |
| Console says the terms could not be verified | The hash computed in the browser differs from the one claimed | Do not approve. Compare the proposal with `GET /v1/proposals/{id}` |
| Console requests return `403` | Opened by a non-loopback host name, or from another origin | Use `http://127.0.0.1:5173` |

Logs go to stderr as JSON, one line per request, with route, status, duration and the kind of principal. They contain no tokens and no request bodies. Metrics are at `/metrics` on both services; `gate_degraded`, `gate_auth_denied_total`, `gate_approval_replays_blocked_total` and `gate_policy_violations_total` are the ones to look at first.

## Recovery

**After a crash or restart.** Start the gate again. It reloads `state.json`, verifies `audit.jsonl`, and checks the log against the event count and head hash saved in state. Open proposals, issued approvals and the kill switch are restored. A consumed approval stays consumed, so a restart cannot cause a second order. An execution left in `SUBMITTING` or `UNKNOWN` is reconciled on its next status read.

**Degraded gate.** `AUDIT_CHAIN_BROKEN` means the log was edited, truncated or does not match state. The gate keeps answering reads, refuses every write, and will not clear this by itself. Keep the files for inspection:

```bash
mv data/gate data/gate.broken-$(date +%Y%m%d-%H%M%S)
make run-gate    # starts with empty state and a new log
```

There is no repair tool, and none is planned for fixture data. `STATE_PERSIST_FAILED` and `AUDIT_UNAVAILABLE` mean the state file or the log could not be written; fix the disk or permissions and restart.

**Agent API.** It keeps no state. Restart it.

## Data and deletion

| Location | Contents | Delete with |
| --- | --- | --- |
| `data/gate/state.json` | Proposals, decisions, approvals (no tokens), executions, simulated portfolio | `rm -rf data` or `make clean` |
| `data/gate/audit.jsonl` | The audit log, including request text as typed | same |
| `reports/` | Evidence from make targets | `rm -rf reports` |
| `bin/`, `web/dist/`, caches | Build output | `make clean` |
| `.venv/`, `.tooling/`, `web/node_modules/` | Dependencies | `rm -rf` each; `make setup` restores them |

Stop the gate before deleting `data/`. A fixture reset does not delete the audit log; removing the directory does. The audit log stores what the user typed, so do not type anything into the prototype that you would not want kept in that file.

All data is synthetic. Nothing is sent anywhere unless you configure the LLM planner, in which case request text and fixture tool results go to the endpoint you chose.
