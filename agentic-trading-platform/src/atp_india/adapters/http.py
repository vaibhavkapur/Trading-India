"""HTTP adapters for the two ports, each behind a transport allowlist.

``AllowlistTransport`` sits under the HTTP client. A request whose method and
path are not on the client's list is refused before a connection is opened,
so the restriction does not depend on the calling code being correct:

* the broker client can only GET the sandbox read endpoints;
* the gate client can only read the gate's clock, register a proposal and
  append an audit event. It cannot reach the approval or execution routes.

The gate enforces the same thing again with the agent credential's scopes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from atp_india.domain.hashing import wire_body
from atp_india.domain.models import BrokerEnvelope, GateTime, OrderProposal, ProposalView
from atp_india.errors import GateError, GateUnavailable, ToolUnavailable, TransportBlocked

Rule = tuple[str, re.Pattern[str]]

_KEY = r"[A-Z]{2,8}:[A-Z0-9][A-Z0-9&_.-]{0,47}"
BROKER_READ_RULES: tuple[Rule, ...] = (
    ("GET", re.compile(r"/sandbox/v1/(instruments|funds|holdings|positions|orders)")),
    ("GET", re.compile(rf"/sandbox/v1/quotes/{_KEY}")),
)
GATE_AGENT_RULES: tuple[Rule, ...] = (
    ("GET", re.compile(r"/v1/time")),
    ("POST", re.compile(r"/v1/proposals")),
    ("POST", re.compile(r"/v1/audit/events")),
)
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class AllowlistTransport(httpx.BaseTransport):
    """Refuse any request whose method and path are not explicitly allowed."""

    def __init__(self, inner: httpx.BaseTransport, rules: Sequence[Rule]) -> None:
        self._inner = inner
        self._rules = tuple(rules)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if not any(request.method == method and pattern.fullmatch(path) for method, pattern in self._rules):
            raise TransportBlocked(request.method, path)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def _client(
    base_url: str, token: str, rules: Sequence[Rule], timeout: float, transport: httpx.BaseTransport | None
) -> httpx.Client:
    inner = transport if transport is not None else httpx.HTTPTransport(retries=0)
    return httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=timeout,
        transport=AllowlistTransport(inner, rules),
        follow_redirects=False,
        trust_env=False,  # no proxy or credentials picked up from the environment
    )


def _decode(response: httpx.Response) -> Any:
    if len(response.content) > _MAX_RESPONSE_BYTES:
        raise GateUnavailable("the gate's response was larger than this client accepts")
    try:
        # Floats are refused: every number the gate sends is an integer.
        return json.loads(response.content, parse_float=_no_floats, parse_constant=_no_floats)
    except ValueError as exc:
        raise GateUnavailable("the gate's response was not valid JSON") from exc


def _no_floats(text: str) -> Any:
    raise ValueError(f"non-integer number {text!r} in a response")


def _send(client: httpx.Client, method: str, path: str, **kwargs: Any) -> Any:
    try:
        response = client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        # Deliberately not retried: a request that may have been received is
        # reported as a failure, never silently sent a second time.
        raise GateUnavailable(f"{method} {path} failed: {type(exc).__name__}") from exc
    body = _decode(response)
    if response.status_code >= 400:
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            raise GateUnavailable(
                f"{method} {path} returned HTTP {response.status_code} without an error envelope"
            )
        details = error.get("details")
        raise GateError(
            response.status_code,
            str(error.get("code", "UNKNOWN")),
            str(error.get("message", "")),
            details if isinstance(details, dict) else None,
        )
    return body


class SandboxHttpTools:
    """``BrokerReadTools`` over the gate's sandbox read endpoints. GET only."""

    def __init__(
        self, base_url: str, token: str, timeout: float = 5.0, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._client = _client(base_url, token, BROKER_READ_RULES, timeout, transport)

    def close(self) -> None:
        self._client.close()

    def _read(self, path: str, params: dict[str, str] | None = None) -> BrokerEnvelope:
        try:
            body = _send(self._client, "GET", path, params=params)
            return BrokerEnvelope.model_validate(body)
        except GateError as exc:
            raise ToolUnavailable(exc.code, exc.message) from exc
        except GateUnavailable as exc:
            raise ToolUnavailable("SOURCE_UNAVAILABLE", exc.message) from exc
        except ValidationError as exc:
            raise ToolUnavailable(
                "TOOL_DATA_INVALID", "the data source returned an unexpected shape"
            ) from exc

    def search_instruments(self, query: str, exchange: str | None) -> BrokerEnvelope:
        params = {"query": query}
        if exchange:
            params["exchange"] = exchange
        return self._read("/sandbox/v1/instruments", params)

    def get_quote(self, instrument_key: str) -> BrokerEnvelope:
        return self._read("/sandbox/v1/quotes/" + quote(instrument_key, safe=":"))

    def get_funds(self) -> BrokerEnvelope:
        return self._read("/sandbox/v1/funds")

    def get_holdings(self) -> BrokerEnvelope:
        return self._read("/sandbox/v1/holdings")

    def get_positions(self) -> BrokerEnvelope:
        return self._read("/sandbox/v1/positions")

    def get_orders(self) -> BrokerEnvelope:
        return self._read("/sandbox/v1/orders")


class HttpPolicyGate:
    """``PolicyGate`` over HTTP, using the agent credential."""

    def __init__(
        self, base_url: str, token: str, timeout: float = 5.0, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._client = _client(base_url, token, GATE_AGENT_RULES, timeout, transport)

    def close(self) -> None:
        self._client.close()

    def time(self) -> GateTime:
        return self._parse(GateTime, _send(self._client, "GET", "/v1/time"))

    def register(self, proposal: OrderProposal) -> ProposalView:
        body = _send(
            self._client,
            "POST",
            "/v1/proposals",
            content=wire_body(proposal),
            headers={"Content-Type": "application/json"},
        )
        return self._parse(ProposalView, body)

    def append_event(
        self, correlation_id: str, event_type: str, payload: dict[str, Any], proposal_id: str = ""
    ) -> None:
        event: dict[str, Any] = {"correlation_id": correlation_id, "type": event_type, "payload": payload}
        if proposal_id:
            event["proposal_id"] = proposal_id
        _send(self._client, "POST", "/v1/audit/events", json=event)

    @staticmethod
    def _parse[T: (GateTime, ProposalView)](model: type[T], body: Any) -> T:
        try:
            return model.model_validate(body)
        except ValidationError as exc:
            raise GateUnavailable(f"the gate's {model.__name__} did not match the contract") from exc
