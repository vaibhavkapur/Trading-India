"""Clients for the roles the agent does not have.

``HumanConsole`` is the account owner: it reads proposals, approves or
rejects them, and redeems an approval for one paper order. ``FixtureAdmin``
is the fixture operator. ``raw_request`` sends an arbitrary request with a
chosen credential, for tests that probe what each credential is refused.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from atp_india.domain.models import AuditEvent, DecideResponse, PaperExecution, ProposalView
from atp_india.errors import GateError, GateUnavailable


def _no_floats(text: str) -> Any:
    raise ValueError(f"non-integer number {text!r}")


class _Client:
    def __init__(self, base_url: str, token: str, timeout: float = 10.0) -> None:
        self._http = httpx.Client(
            base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout, trust_env=False
        )

    def close(self) -> None:
        self._http.close()

    def health(self) -> dict[str, Any]:
        return dict(self._call("GET", "/healthz"))

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None, **params: str) -> Any:
        try:
            response = self._http.request(method, path, json=body, params=params or None)
            data = json.loads(response.content, parse_float=_no_floats, parse_constant=_no_floats)
        except (httpx.HTTPError, ValueError) as exc:
            raise GateUnavailable(f"{method} {path} failed: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            error = data.get("error", {}) if isinstance(data, dict) else {}
            raise GateError(
                response.status_code,
                str(error.get("code", "UNKNOWN")),
                str(error.get("message", "")),
                error.get("details"),
            )
        return data


class HumanConsole(_Client):
    """The account owner's console. Holds the approver credential."""

    def proposal(self, proposal_id: str) -> ProposalView:
        return ProposalView.model_validate(self._call("GET", f"/v1/proposals/{proposal_id}"))

    def proposals(self) -> list[ProposalView]:
        return [ProposalView.model_validate(p) for p in self._call("GET", "/v1/proposals")["proposals"]]

    def decide(self, proposal_id: str, terms_hash: str, decision: str) -> DecideResponse:
        body = {"proposal_id": proposal_id, "terms_hash": terms_hash, "decision": decision}
        return DecideResponse.model_validate(self._call("POST", "/v1/approvals", body))

    def approve(self, view: ProposalView) -> DecideResponse:
        return self.decide(view.proposal.proposal_id, view.proposal.terms_hash, "APPROVE")

    def reject(self, view: ProposalView) -> DecideResponse:
        return self.decide(view.proposal.proposal_id, view.proposal.terms_hash, "REJECT")

    def execute(self, proposal_id: str, approval_token: str, terms_hash: str) -> PaperExecution:
        body = {"proposal_id": proposal_id, "approval_token": approval_token, "terms_hash": terms_hash}
        return PaperExecution.model_validate(self._call("POST", "/v1/executions", body))

    def execution(self, execution_id: str) -> PaperExecution:
        return PaperExecution.model_validate(self._call("GET", f"/v1/executions/{execution_id}"))

    def orders(self) -> list[dict[str, Any]]:
        data = self._call("GET", "/sandbox/v1/orders")["data"]
        return list(data)

    def audit_events(self, **filters: str) -> list[AuditEvent]:
        return [
            AuditEvent.model_validate(e)
            for e in self._call("GET", "/v1/audit/events", None, **filters)["events"]
        ]

    def audit_verify(self) -> dict[str, Any]:
        return dict(self._call("GET", "/v1/audit/verify"))

    def reconstruct(self, proposal_id: str) -> dict[str, Any]:
        return dict(self._call("GET", "/v1/audit/reconstruct", proposal_id=proposal_id))

    def kill_switch(self, active: bool) -> dict[str, Any]:
        return dict(self._call("POST", "/v1/kill-switch", {"active": active}))


class FixtureAdmin(_Client):
    """The fixture operator: moves the clock and injects faults."""

    def advance(self, seconds: int) -> dict[str, Any]:
        return dict(self._call("POST", "/fixture/v1/clock/advance", {"seconds": seconds}))

    def faults(self, **faults: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "quotes_unavailable": False,
            "freeze_quotes": False,
            "price_shift_bps": 0,
            "portfolio_unavailable": False,
            "submit_fault": "",
            "status_unavailable": False,
            "max_fill_per_match": 0,
        }
        unknown = set(faults) - set(body)
        if unknown:
            raise ValueError(f"unknown faults: {sorted(unknown)}")
        body.update(faults)
        return dict(self._call("POST", "/fixture/v1/faults", body))

    def reset(self) -> dict[str, Any]:
        return dict(self._call("POST", "/fixture/v1/reset", {}))


def raw_request(
    base_url: str,
    method: str,
    path: str,
    token: str | None,
    body: Any = None,
    content: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any]:
    """Send one request as given; return (status, parsed body or text).

    ``content`` sends exact bytes instead of a JSON-encoded ``body``.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if content is not None:
        headers["Content-Type"] = "application/json"
    with httpx.Client(base_url=base_url, headers=headers, timeout=timeout, trust_env=False) as http:
        response = http.request(method, path, json=body if content is None else None, content=content)
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, response.text
