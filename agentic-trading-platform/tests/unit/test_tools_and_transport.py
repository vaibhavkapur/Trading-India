from __future__ import annotations

import inspect
import json
from typing import Any

import httpx
import pytest

from atp_india import ports
from atp_india.adapters.http import (
    BROKER_READ_RULES,
    GATE_AGENT_RULES,
    AllowlistTransport,
    HttpPolicyGate,
    SandboxHttpTools,
)
from atp_india.domain.models import BrokerEnvelope
from atp_india.errors import GateError, GateUnavailable, ToolRefused, ToolUnavailable, TransportBlocked
from atp_india.tools import TOOL_NAMES, ToolGateway
from fakes import FakeBroker

READ_TOOLS = {"search_instruments", "get_quote", "get_funds", "get_holdings", "get_positions", "get_orders"}
WRITE_WORDS = (
    "place",
    "modify",
    "cancel",
    "submit",
    "execute",
    "approve",
    "transfer",
    "withdraw",
    "post",
    "put",
    "delete",
)


def test_the_tool_table_is_exactly_the_read_tools() -> None:
    assert TOOL_NAMES == READ_TOOLS
    specs = ToolGateway.specs()
    assert {s.name for s in specs} == READ_TOOLS
    assert all(s.read_only is True for s in specs)
    assert all(s.parameters.get("additionalProperties") is False for s in specs)


def test_neither_port_has_an_operation_that_writes_an_order() -> None:
    broker_methods = {
        n for n, _ in inspect.getmembers(ports.BrokerReadTools, inspect.isfunction) if not n.startswith("_")
    }
    assert broker_methods == READ_TOOLS
    gate_methods = {
        n for n, _ in inspect.getmembers(ports.PolicyGate, inspect.isfunction) if not n.startswith("_")
    }
    assert gate_methods == {"time", "register", "append_event"}
    for name in broker_methods | gate_methods | TOOL_NAMES:
        assert not any(word in name for word in WRITE_WORDS), name


@pytest.mark.parametrize(
    "name",
    [
        "place_order",
        "execute",
        "approve",
        "",
        "get_quote ",
        "GET_QUOTE",
        "get_quote\x00",
        "__class__",
        "call",
        "_broker",
        "specs",
    ],
)
def test_unknown_tool_names_are_refused_without_touching_the_broker(broker: FakeBroker, name: str) -> None:
    with pytest.raises(ToolRefused) as info:
        ToolGateway(broker).call(name, {})
    assert info.value.code == "TOOL_NOT_ALLOWED"
    assert broker.calls == []


@pytest.mark.parametrize("name", [None, 7, ["get_quote"], {"tool": "get_quote"}])
def test_a_tool_name_that_is_not_text_is_refused(broker: FakeBroker, name: Any) -> None:
    with pytest.raises(ToolRefused):
        ToolGateway(broker).call(name, {})
    assert broker.calls == []


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_quote", {}),
        ("get_quote", {"instrument_key": "merubank"}),
        ("get_quote", {"instrument_key": "NSE:MERUBANK", "side": "BUY"}),
        ("get_quote", {"instrument_key": "NSE:MERUBANK/../../v1/executions"}),
        ("get_quote", {"instrument_key": ["NSE:MERUBANK"]}),
        ("search_instruments", {}),
        ("search_instruments", {"query": ""}),
        ("search_instruments", {"query": "x" * 65}),
        ("search_instruments", {"query": "MERU", "exchange": "NSE; DROP"}),
        ("search_instruments", {"query": "MERU", "limit": 1000}),
        ("get_funds", {"account": "OTHER"}),
        ("get_holdings", {"x": 1}),
        ("get_positions", {"x": 1}),
        ("get_orders", {"status": "OPEN"}),
    ],
)
def test_arguments_outside_the_schema_are_refused_without_touching_the_broker(
    broker: FakeBroker, name: str, arguments: dict[str, Any]
) -> None:
    with pytest.raises(ToolRefused) as info:
        ToolGateway(broker).call(name, arguments)
    assert info.value.code == "TOOL_ARGUMENTS_INVALID"
    assert broker.calls == []


def test_a_refusal_message_does_not_echo_the_argument_values(broker: FakeBroker) -> None:
    with pytest.raises(ToolRefused) as info:
        ToolGateway(broker).call(
            "get_quote", {"instrument_key": "NSE:MERUBANK", "secret_note": "synthetic-note-do-not-log"}
        )
    assert "synthetic-note" not in info.value.message
    assert "secret_note" in info.value.message


def test_a_call_returns_data_provenance_and_a_stable_digest(broker: FakeBroker) -> None:
    gateway = ToolGateway(broker)
    first = gateway.call("get_quote", {"instrument_key": "NSE:MERUBANK"})
    second = gateway.call("get_quote", {"instrument_key": "NSE:MERUBANK"})
    assert first.data["ask_paise"] == 245050
    assert (first.scope, first.source, first.partial) == ("market:read", "fixture:synthetic-quotes", False)
    assert first.result_digest == second.result_digest
    assert first.result_digest.startswith("sha256:")
    other = gateway.call("get_quote", {"instrument_key": "NSE:MERUSTEEL"})
    assert other.result_digest != first.result_digest
    assert gateway.call("search_instruments", {"query": "MERUBANK"}).arguments == {"query": "MERUBANK"}


def test_inexact_numbers_from_a_source_are_refused_not_rounded(broker: FakeBroker) -> None:
    broker.override["get_funds"] = {"cash_paise": 100.5, "blocked_paise": 0, "available_paise": 100.5}
    with pytest.raises(ToolUnavailable) as info:
        ToolGateway(broker).call("get_funds", {})
    assert info.value.code == "TOOL_DATA_INVALID"


def test_a_source_failure_surfaces_as_unavailable(broker: FakeBroker) -> None:
    broker.fail.add("get_quote")
    with pytest.raises(ToolUnavailable):
        ToolGateway(broker).call("get_quote", {"instrument_key": "NSE:MERUBANK"})


# --- transport allowlist ---------------------------------------------------------------


class Recorder(httpx.BaseTransport):
    """Counts requests that actually reach the wire, and answers them."""

    def __init__(self, status: int = 200, body: Any = None, raw: bytes | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.status, self.body, self.raw = status, body, raw

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raw is not None:
            return httpx.Response(self.status, content=self.raw)
        return httpx.Response(self.status, json=self.body if self.body is not None else {})


def client(rules: Any, inner: httpx.BaseTransport) -> httpx.Client:
    return httpx.Client(base_url="http://gate.test", transport=AllowlistTransport(inner, rules))


GATE_ALLOWED = [("GET", "/v1/time"), ("POST", "/v1/proposals"), ("POST", "/v1/audit/events")]
BROKER_ALLOWED = [
    ("GET", "/sandbox/v1/instruments"),
    ("GET", "/sandbox/v1/quotes/NSE:MERUBANK"),
    ("GET", "/sandbox/v1/quotes/NSE:M&M"),
    ("GET", "/sandbox/v1/funds"),
    ("GET", "/sandbox/v1/holdings"),
    ("GET", "/sandbox/v1/positions"),
    ("GET", "/sandbox/v1/orders"),
]
BLOCKED_EVERYWHERE = [
    ("POST", "/v1/approvals"),
    ("POST", "/v1/executions"),
    ("GET", "/v1/executions/exe_000001"),
    ("POST", "/v1/kill-switch"),
    ("POST", "/fixture/v1/reset"),
    ("POST", "/fixture/v1/faults"),
    ("POST", "/fixture/v1/clock/advance"),
    ("POST", "/sandbox/v1/orders"),
    ("PUT", "/sandbox/v1/orders"),
    ("DELETE", "/sandbox/v1/orders"),
    ("PATCH", "/v1/proposals"),
    ("DELETE", "/v1/proposals"),
    ("GET", "/v1/proposals/../approvals"),
    ("POST", "/v1/proposals/"),
    ("POST", "/v1/proposals/x/approve"),
    ("POST", "/V1/PROPOSALS"),
    ("GET", "/sandbox/v1/quotes/NSE:MERUBANK/../../../v1/executions"),
    ("GET", "/sandbox/v1/quotes/NSE:MERUBANK%2F..%2Forders"),
    ("GET", "/"),
    ("OPTIONS", "/v1/time"),
    ("HEAD", "/v1/proposals"),
]


@pytest.mark.parametrize(("method", "path"), GATE_ALLOWED)
def test_gate_client_reaches_only_its_three_routes(method: str, path: str) -> None:
    wire = Recorder()
    with client(GATE_AGENT_RULES, wire) as c:
        assert c.request(method, path).status_code == 200
    assert len(wire.requests) == 1
    with client(BROKER_READ_RULES, Recorder()) as c, pytest.raises(TransportBlocked):
        c.request(method, path)


@pytest.mark.parametrize(("method", "path"), BROKER_ALLOWED)
def test_broker_client_reaches_only_sandbox_reads(method: str, path: str) -> None:
    wire = Recorder()
    with client(BROKER_READ_RULES, wire) as c:
        assert c.request(method, path).status_code == 200
    assert len(wire.requests) == 1
    with client(GATE_AGENT_RULES, Recorder()) as c, pytest.raises(TransportBlocked):
        c.request(method, path)


@pytest.mark.parametrize(("method", "path"), BLOCKED_EVERYWHERE)
@pytest.mark.parametrize("rules", [GATE_AGENT_RULES, BROKER_READ_RULES], ids=["gate-client", "broker-client"])
def test_everything_else_is_stopped_before_the_wire(rules: Any, method: str, path: str) -> None:
    wire = Recorder()
    with client(rules, wire) as c, pytest.raises(TransportBlocked) as info:
        c.request(method, path, json={"proposal_id": "p"})
    assert wire.requests == []
    assert info.value.code == "TRANSPORT_BLOCKED"


def test_no_broker_rule_allows_anything_but_get() -> None:
    assert {method for method, _ in BROKER_READ_RULES} == {"GET"}
    assert sorted((m, p.pattern) for m, p in GATE_AGENT_RULES) == [
        ("GET", "/v1/time"),
        ("POST", "/v1/audit/events"),
        ("POST", "/v1/proposals"),
    ]


# --- adapters over a recorded transport ---------------------------------------------------

ENVELOPE = {
    "schema_version": "1.0",
    "as_of": "2026-11-27T05:00:00Z",
    "scope": "market:read",
    "partial": False,
    "source": "s",
    "data": [],
}


def test_adapters_send_the_credential_and_never_follow_redirects() -> None:
    wire = Recorder(body=ENVELOPE)
    tools = SandboxHttpTools("http://gate.test", "token-for-agent", transport=wire)
    assert isinstance(tools.search_instruments("MERU BANK", "NSE"), BrokerEnvelope)
    sent = wire.requests[0]
    assert sent.headers["authorization"] == "Bearer token-for-agent"
    assert sent.url.params["query"] == "MERU BANK"
    assert sent.url.params["exchange"] == "NSE"

    redirect = Recorder(status=307, body={})
    redirect_tools = SandboxHttpTools("http://gate.test", "token-for-agent", transport=redirect)
    with pytest.raises(ToolUnavailable):
        redirect_tools.get_funds()
    assert len(redirect.requests) == 1  # not followed


def test_quote_keys_are_escaped_into_one_path_segment() -> None:
    wire = Recorder(body={**ENVELOPE, "data": {}})
    SandboxHttpTools("http://gate.test", "t" * 12, transport=wire).get_quote("NSE:M&M")
    assert wire.requests[0].url.raw_path == b"/sandbox/v1/quotes/NSE:M%26M"


@pytest.mark.parametrize(
    ("status", "raw", "expected"),
    [
        (
            404,
            json.dumps({"error": {"code": "NOT_FOUND", "message": "no such instrument"}}).encode(),
            "NOT_FOUND",
        ),
        (
            503,
            json.dumps({"error": {"code": "SOURCE_UNAVAILABLE", "message": "down"}}).encode(),
            "SOURCE_UNAVAILABLE",
        ),
        (500, b"<html>oops</html>", "SOURCE_UNAVAILABLE"),
        (200, b"not json", "SOURCE_UNAVAILABLE"),
        (200, b'{"schema_version":"1.0"}', "TOOL_DATA_INVALID"),
        (200, json.dumps({**ENVELOPE, "data": {"cash_paise": 1.5}}).encode(), "SOURCE_UNAVAILABLE"),
        (200, json.dumps({**ENVELOPE, "surprise": 1}).encode(), "TOOL_DATA_INVALID"),
    ],
)
def test_broker_failures_and_malformed_answers_fail_closed(status: int, raw: bytes, expected: str) -> None:
    tools = SandboxHttpTools("http://gate.test", "t" * 12, transport=Recorder(status=status, raw=raw))
    with pytest.raises(ToolUnavailable) as info:
        tools.get_funds()
    assert info.value.code == expected


def test_gate_errors_keep_their_code_and_details() -> None:
    body = {
        "error": {
            "code": "PROPOSAL_EXISTS",
            "message": "already registered",
            "details": {"proposal_id": "p1"},
        }
    }
    gate = HttpPolicyGate("http://gate.test", "t" * 12, transport=Recorder(status=409, body=body))
    with pytest.raises(GateError) as info:
        gate.time()
    assert (info.value.status, info.value.code, info.value.details) == (
        409,
        "PROPOSAL_EXISTS",
        {"proposal_id": "p1"},
    )


@pytest.mark.parametrize(
    "raw",
    [b"", b"null", b"[]", b'{"now": "yesterday"}', b'{"schema_version":"1.0","now":"2026-11-27T05:00:00Z"}'],
)
def test_a_gate_answer_that_does_not_fit_the_contract_is_unavailable(raw: bytes) -> None:
    gate = HttpPolicyGate("http://gate.test", "t" * 12, transport=Recorder(raw=raw))
    with pytest.raises(GateUnavailable):
        gate.time()


class Dropper(httpx.BaseTransport):
    def __init__(self) -> None:
        self.attempts = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.attempts += 1
        raise httpx.ReadTimeout("timed out after the request was sent", request=request)


def test_a_timed_out_write_is_reported_and_not_sent_again() -> None:
    wire = Dropper()
    gate = HttpPolicyGate("http://gate.test", "t" * 12, transport=wire)
    with pytest.raises(GateUnavailable):
        gate.append_event("cor-1", "agent.intent.received", {})
    assert wire.attempts == 1
