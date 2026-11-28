#!/usr/bin/env python3
"""Drive the running services over HTTP, the way a client would.

Start the two services first, each in its own terminal:

    make run-gate
    make run-agent

then run:

    python3 examples/walkthrough.py

It uses only the standard library and the public loopback placeholders (or
the same environment variables the services read). It talks to the fixture
gate only: the venue is simulated and every instrument and price is invented.

The script checks each answer and exits non-zero if any step does not behave
as described, so it doubles as a smoke test of a running stack. For the same
flow without starting anything, use `make demo`.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

AGENT_URL = os.environ.get("ATP_API_URL", "http://127.0.0.1:8000").rstrip("/")
GATE_URL = os.environ.get("ATP_GATE_URL", "http://127.0.0.1:8080").rstrip("/")
# Public loopback placeholders unless overridden; see .env.example.
API_TOKEN = os.environ.get("ATP_API_TOKEN", "dev-api-token")
AGENT_TOKEN = os.environ.get("GATE_AGENT_TOKEN", "dev-agent-token")
APPROVER_TOKEN = os.environ.get("GATE_APPROVER_TOKEN", "dev-approver-token")

failures: list[str] = []


def call(method: str, url: str, token: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - loopback http by design
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")
    except urllib.error.URLError as error:
        sys.exit(f"cannot reach {url}: {error.reason}. Are `make run-gate` and `make run-agent` running?")


def rupees(paise: int) -> str:
    return f"Rs {paise // 100:,}.{paise % 100:02d}"


def step(title: str, ok: bool, detail: str) -> None:
    print(f"[{'ok' if ok else 'UNEXPECTED'}] {title}\n       {detail}")
    if not ok:
        failures.append(title)


def error_code(body: Any) -> str:
    return str((body or {}).get("error", {}).get("code", "none"))


def main() -> int:
    status, health = call("GET", f"{GATE_URL}/healthz", APPROVER_TOKEN)
    step(
        "the gate is a fixture-mode paper gate",
        status == 200 and health["mode"] == "fixture" and health["environment"] == "PAPER_SIMULATED",
        f"mode={health.get('mode')} environment={health.get('environment')} gate clock={health.get('now')}",
    )
    if failures:
        return 1

    def ask(text: str, **selections: str) -> Any:
        body = {"text": text, "selections": selections, "supersedes": None}
        status, outcome = call("POST", f"{AGENT_URL}/v1/intents", API_TOKEN, body)
        if status != 200:
            sys.exit(f"the agent API answered {status}: {outcome}")
        return outcome

    # 1. An ambiguous request is asked about, not guessed.
    out = ask("Buy 10 shares of MERUBANK")
    options = [o["value"] for o in (out.get("clarification") or {}).get("options", [])]
    step(
        '"Buy 10 shares of MERUBANK" needs clarification',
        out["status"] == "NEEDS_CLARIFICATION" and options == ["BSE:MERUBANK", "NSE:MERUBANK"],
        f"status={out['status']} options={options} proposal={out['proposal']}",
    )

    # 2. With the owner's answers the agent researches and proposes.
    out = ask("Buy 10 shares of MERUBANK", instrument_key="NSE:MERUBANK", product="CNC")
    view = out.get("proposal") or {}
    proposal = view.get("proposal") or {}
    step(
        "the answered request becomes a proposal awaiting approval",
        out["status"] == "PROPOSED" and view.get("status") == "AWAITING_APPROVAL",
        f"{proposal.get('side')} {proposal.get('quantity')} {proposal.get('instrument', {}).get('instrument_key')} "
        f"{proposal.get('product')} limit {rupees(proposal.get('limit_price_paise') or 0)} "
        f"value {rupees(proposal.get('notional_paise') or 0)}; terms {proposal.get('terms_hash')}",
    )
    if failures:
        return 1
    proposal_id, terms_hash = proposal["proposal_id"], proposal["terms_hash"]

    # 3. The agent's credential cannot approve.
    body = {"proposal_id": proposal_id, "terms_hash": terms_hash, "decision": "APPROVE"}
    status, refused = call("POST", f"{GATE_URL}/v1/approvals", AGENT_TOKEN, body)
    step(
        "the agent's own credential cannot approve",
        status == 403 and error_code(refused) == "SCOPE_DENIED",
        f"HTTP {status} {error_code(refused)}",
    )

    # 4. Approving different terms is refused.
    other = "sha256:" + "0" * 64
    status, refused = call("POST", f"{GATE_URL}/v1/approvals", APPROVER_TOKEN, {**body, "terms_hash": other})
    step(
        "an approval that names other terms is refused",
        status == 409 and error_code(refused) == "TERMS_HASH_MISMATCH",
        f"HTTP {status} {error_code(refused)}",
    )

    # 5. The owner approves exactly these terms and receives a one-use token.
    status, granted = call("POST", f"{GATE_URL}/v1/approvals", APPROVER_TOKEN, body)
    token = (granted or {}).get("approval_token") or ""
    step(
        "the owner approves these exact terms",
        status == 200 and bool(token) and granted["proposal"]["status"] == "APPROVED",
        f"HTTP {status} approval {granted.get('approval', {}).get('approval_id')} "
        f"expires {granted.get('approval', {}).get('expires_at')} (token not shown)",
    )
    if failures:
        return 1

    # 6. Redeeming the approval places one simulated order.
    redeem = {"proposal_id": proposal_id, "approval_token": token, "terms_hash": terms_hash}
    status, execution = call("POST", f"{GATE_URL}/v1/executions", APPROVER_TOKEN, redeem)
    step(
        "redeeming the approval fills on the simulated venue",
        status == 200
        and execution["outcome"] == "ACKED"
        and execution["filled_quantity"] == proposal["quantity"],
        f"HTTP {status} {execution.get('outcome')}/{execution.get('status')} filled {execution.get('filled_quantity')} "
        f"at {rupees(execution.get('avg_fill_price_paise') or 0)}, charges {rupees(execution.get('charges_paise') or 0)}, "
        f"{execution.get('environment')}",
    )

    # 7. The same approval cannot place a second order.
    status, refused = call("POST", f"{GATE_URL}/v1/executions", APPROVER_TOKEN, redeem)
    _, orders = call("GET", f"{GATE_URL}/sandbox/v1/orders", APPROVER_TOKEN)
    placed = orders.get("data", orders) if isinstance(orders, dict) else orders
    step(
        "the same approval cannot be used twice",
        status == 409 and error_code(refused) == "APPROVAL_CONSUMED" and len(placed) == 1,
        f"HTTP {status} {error_code(refused)}; orders at the venue: {len(placed)}",
    )

    # 8. The audit log alone explains what happened.
    status, trail = call("GET", f"{GATE_URL}/v1/audit/reconstruct?proposal_id={proposal_id}", APPROVER_TOKEN)
    replays = [d.get("replay_matches") for d in trail.get("decisions", [])]
    step(
        "the audit log reconstructs the decision",
        status == 200 and trail["complete"] and trail["chain"]["ok"] and all(replays) and len(replays) == 2,
        f"complete={trail.get('complete')} chain ok={trail.get('chain', {}).get('ok')} "
        f"events={len(trail.get('timeline', []))} policy decisions replayed with the same result={replays}",
    )

    print(f"\n{'all steps behaved as described' if not failures else f'{len(failures)} step(s) did not'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
