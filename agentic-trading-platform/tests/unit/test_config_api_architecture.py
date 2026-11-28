from __future__ import annotations

import ast
import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from atp_india.agent import Agent
from atp_india.api import MAX_BODY_BYTES, build_planner, create_app
from atp_india.config import DEV_AGENT_TOKEN, DEV_API_TOKEN, Settings, is_loopback, load
from atp_india.errors import ConfigError, GateUnavailable
from atp_india.metrics import Metrics
from atp_india.planner.llm import LLMPlanner
from atp_india.planner.rules import RuleBasedPlanner
from fakes import FakeBroker, FakeGate

SRC = Path(__file__).resolve().parents[2] / "src" / "atp_india"
TOKEN = "unit-test-api-token"


def settings(**env: str) -> Settings:
    return load(env.get)


# --- configuration -----------------------------------------------------------------------


def test_defaults_are_fixture_mode_on_loopback_with_the_rule_planner() -> None:
    s = settings()
    assert (s.mode, s.host, s.port, s.gate_url, s.planner, s.agent_id) == (
        "fixture", "127.0.0.1", 8000, "http://127.0.0.1:8080", "rule", "atp-agent",
    )  # fmt: skip
    assert (s.api_token, s.gate_agent_token) == (DEV_API_TOKEN, DEV_AGENT_TOKEN)
    assert s.uses_dev_credentials
    assert s.proposal_ttl_seconds == 300


def test_env_example_lists_every_setting_with_its_real_default() -> None:
    root = SRC.parents[1]
    lines = (root / ".env.example").read_text().splitlines()
    example = dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))

    # Loading the example gives exactly the built-in defaults.
    assert load(example.get) == settings()

    # Every variable any component reads is listed, and nothing else is.
    sources = [
        SRC / "config.py",
        root / "gate" / "internal" / "config" / "config.go",
        root / "web" / "server" / "proxy.ts",
    ]
    read = set()
    for source in sources:
        read |= set(re.findall(r"""["'.]((?:ATP|GATE|FIXTURE)_[A-Z_]+|TRADING_MODE)\b""", source.read_text()))
    assert set(example) == read
    for name, default in {
        "GATE_ADDR": "127.0.0.1:8080",
        "GATE_AGENT_TOKEN": DEV_AGENT_TOKEN,
        "ATP_API_TOKEN": DEV_API_TOKEN,
        "FIXTURE_CLOCK": "ticking",
    }.items():
        assert example[name] == default


@pytest.mark.parametrize(
    "mode", ["live", "LIVE", "production", "real", "Fixture", "paper", "sandbox", "live_read_only"]
)
def test_no_mode_other_than_fixture_starts(mode: str) -> None:
    with pytest.raises(ConfigError):
        settings(TRADING_MODE=mode)


def test_the_refusal_says_whether_a_mode_is_planned_or_unknown() -> None:
    # Someone who sets a mode named in the plan should learn it is not built
    # yet, not that the name is wrong; and nobody should be told "live" is.
    for planned in ("paper", "sandbox", "live_read_only"):
        with pytest.raises(ConfigError, match="is not implemented; only fixture mode exists"):
            settings(TRADING_MODE=planned)
    with pytest.raises(ConfigError, match="is not recognised; there is no live execution mode"):
        settings(TRADING_MODE="live")


@pytest.mark.parametrize(
    "env",
    [
        {"ATP_API_HOST": "0.0.0.0"},  # noqa: S104 - asserting that this is refused
        {"ATP_GATE_URL": "https://gate.example.com"},
        {"ATP_API_HOST": "0.0.0.0", "ATP_API_TOKEN": "unit-strong-token-1"},  # noqa: S104
        {"ATP_GATE_URL": "https://gate.example.com", "GATE_AGENT_TOKEN": "unit-strong-token-1"},
    ],
)
def test_dev_placeholder_credentials_are_refused_off_loopback(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="loopback only"):
        settings(**env)


@pytest.mark.parametrize(
    "env",
    [
        {"ATP_API_TOKEN": "short"},
        {"GATE_AGENT_TOKEN": "short"},
        {"ATP_API_TOKEN": "unit-same-token-twice", "GATE_AGENT_TOKEN": "unit-same-token-twice"},
        {"ATP_GATE_URL": "ftp://127.0.0.1"},
        {"ATP_GATE_URL": "http://user:pass@127.0.0.1:8080"},  # pragma: allowlist secret - asserting refusal
        {"ATP_GATE_URL": "http://127.0.0.1:8080/v1/executions"},
        {"ATP_GATE_URL": "http://127.0.0.1:8080?x=1"},
        {"ATP_GATE_URL": "not a url"},
        {
            "ATP_GATE_URL": "http://gate.example.com",
            "ATP_API_TOKEN": "unit-strong-api-token-1",
            "GATE_AGENT_TOKEN": "unit-strong-agent-token-1",
        },
        {"ATP_API_PORT": "0"},
        {"ATP_API_PORT": "eighty"},
        {"ATP_MAX_PLANNER_STEPS": "0"},
        {"ATP_MAX_PLANNER_STEPS": "1000"},
        {"ATP_PROPOSAL_TTL_SECONDS": "5"},
        {"ATP_PLANNER": "gpt"},
        {"ATP_PLANNER": "llm"},
        {"ATP_PLANNER": "llm", "ATP_LLM_BASE_URL": "https://llm.example.com/v1", "ATP_LLM_MODEL": "m"},
        {
            "ATP_PLANNER": "llm",
            "ATP_LLM_BASE_URL": "http://llm.example.com/v1",
            "ATP_LLM_MODEL": "m",
            "ATP_LLM_API_KEY": "k",
        },
    ],
)
def test_bad_configuration_is_refused_rather_than_guessed(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        settings(**env)


def test_real_credentials_allow_a_remote_gate_over_https() -> None:
    s = settings(
        ATP_GATE_URL="https://gate.example.com/",
        ATP_API_TOKEN="unit-strong-api-token-1",
        GATE_AGENT_TOKEN="unit-strong-agent-token-1",
    )
    assert s.gate_url == "https://gate.example.com"
    assert not s.uses_dev_credentials


def test_settings_never_print_credentials() -> None:
    s = settings(
        ATP_API_TOKEN="unit-api-token-value-1", GATE_AGENT_TOKEN="unit-agent-token-value-1", ATP_PLANNER="llm",
        ATP_LLM_BASE_URL="https://llm.example.com/v1", ATP_LLM_MODEL="m", ATP_LLM_API_KEY="unit-llm-key-value-1",
    )  # fmt: skip
    for shown in (repr(s), str(s), f"{s}"):
        assert "api-token-value-1" not in shown
        assert "agent-token-value-1" not in shown
        assert "llm-key-value-1" not in shown


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("localhost", True),
        ("0.0.0.0", False),  # noqa: S104 - asserting that this is *not* treated as loopback
        ("10.0.0.5", False),
        ("example.com", False),
        ("", False),
    ],
)
def test_is_loopback(host: str, expected: bool) -> None:
    assert is_loopback(host) is expected


def test_planner_selection() -> None:
    assert isinstance(build_planner(settings()), RuleBasedPlanner)
    llm = build_planner(
        settings(
            ATP_PLANNER="llm",
            ATP_LLM_BASE_URL="https://llm.example.com/v1",
            ATP_LLM_MODEL="m",
            ATP_LLM_API_KEY="k" * 12,
        )
    )
    assert isinstance(llm, LLMPlanner)
    assert llm.name == "llm:m"


# --- API -----------------------------------------------------------------------------------


@pytest.fixture
def api(broker: FakeBroker, gate: FakeGate) -> TestClient:
    agent = Agent(RuleBasedPlanner(), broker, gate, agent_id="atp-agent")
    return TestClient(create_app(settings(ATP_API_TOKEN=TOKEN), agent), raise_server_exceptions=False)


AUTH = {"Authorization": f"Bearer {TOKEN}"}


def test_route_table_is_exactly_four_routes(api: TestClient) -> None:
    routes = sorted((tuple(sorted(r.methods)), r.path) for r in api.app.routes if hasattr(r, "methods"))  # type: ignore[attr-defined]
    assert routes == [
        (("GET",), "/healthz"),
        (("GET",), "/metrics"),
        (("GET",), "/v1/tools"),
        (("POST",), "/v1/intents"),
    ]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/approvals"), ("POST", "/v1/executions"), ("POST", "/v1/orders"), ("POST", "/v1/proposals"),
        ("GET", "/v1/intents"), ("PUT", "/v1/intents"), ("DELETE", "/v1/intents"), ("POST", "/v1/tools"),
        ("POST", "/v1/tools/place_order"), ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/redoc"), ("GET", "/"),
    ],
)  # fmt: skip
def test_nothing_else_is_served(api: TestClient, method: str, path: str) -> None:
    response = api.request(method, path, headers=AUTH, json={})
    assert response.status_code == 404
    assert response.json() == {"error": {"code": "NOT_FOUND", "message": "no such route"}}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": TOKEN},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": "Bearer unit-wrong-token-value"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Bearer {TOKEN[:-1]}"},
        {"Authorization": "Bearer "},
        {"Authorization": f"Bearer  {TOKEN}"},
        {"X-Api-Key": TOKEN},
    ],
)
def test_protected_routes_need_the_exact_bearer_token(
    api: TestClient, gate: FakeGate, headers: dict[str, str]
) -> None:
    for response in (
        api.post("/v1/intents", json={"text": "buy 10 NSE:MERUBANK cnc"}, headers=headers),
        api.get("/v1/tools", headers=headers),
    ):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHENTICATED"
        assert TOKEN not in response.text
    assert gate.events == []


def test_health_and_metrics_are_open_and_carry_no_secrets(api: TestClient) -> None:
    health = api.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "mode": "fixture",
        "planner": "rule-based-v1",
        "version": "0.1.0",
    }
    api.post("/v1/intents", json={"text": "buy 10 NSE:MERUBANK cnc"}, headers=AUTH)
    api.post("/v1/intents", json={"text": "buy MERUBANK"}, headers=AUTH)
    api.post("/v1/intents", json={"text": "x"}, headers={"Authorization": "Bearer nope-nope-nope"})
    metrics = api.get("/metrics")
    assert metrics.status_code == 200
    assert 'agent_intents_total{status="PROPOSED"} 1' in metrics.text
    assert 'agent_intents_total{status="NEEDS_CLARIFICATION"} 1' in metrics.text
    assert "agent_auth_failures_total 1" in metrics.text
    assert "agent_intent_duration_seconds_count 2" in metrics.text
    assert TOKEN not in metrics.text
    assert "MERUBANK" not in metrics.text


def test_an_intent_returns_a_proposal_and_security_headers(api: TestClient) -> None:
    response = api.post("/v1/intents", json={"text": "Buy 10 MERUBANK on NSE for delivery"}, headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "PROPOSED"
    assert body["proposal"]["proposal"]["quantity"] == 10
    assert body["proposal"]["approval"] is None
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_selections_and_supersedes_are_accepted(api: TestClient) -> None:
    body = {
        "text": "Buy 10 MERUBANK",
        "selections": {"instrument_key": "NSE:MERUBANK", "product": "CNC"},
        "supersedes": "prop-1",
    }
    out = api.post("/v1/intents", json=body, headers=AUTH).json()
    assert out["status"] == "PROPOSED"
    assert out["proposal"]["proposal"]["supersedes"] == "prop-1"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"text": ""},
        {"text": "x" * 1001},
        {"text": 5},
        {"text": "buy", "approve": True},
        {"text": "buy", "approval_token": "apv1.a.b"},
        {"text": "buy", "selections": {"instrument_key": "merubank"}},
        {"text": "buy", "selections": {"product": "NRML"}},
        {"text": "buy", "selections": {"quantity": 10}},
        {"text": "buy", "supersedes": "../../etc"},
        {"text": "buy", "selections": None},
        ["text"],
        "text",
    ],
)
def test_requests_outside_the_contract_are_rejected_without_echo(
    api: TestClient, gate: FakeGate, body: Any
) -> None:
    response = api.post("/v1/intents", json=body, headers=AUTH)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "INVALID_REQUEST"
    assert "apv1" not in response.text
    assert "x" * 50 not in response.text
    assert gate.events == []


def test_malformed_and_oversized_bodies_are_rejected(api: TestClient, gate: FakeGate) -> None:
    headers = {**AUTH, "Content-Type": "application/json"}
    assert api.post("/v1/intents", content=b"{not json", headers=headers).status_code == 422
    big = json.dumps({"text": "buy", "pad": "x" * MAX_BODY_BYTES}).encode()
    response = api.post("/v1/intents", content=big, headers=headers)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    def chunks() -> Any:
        yield b'{"text": "buy 10 NSE:MERUBANK cnc"}'

    response = api.post("/v1/intents", content=chunks(), headers=headers)  # no Content-Length
    assert response.status_code == 411
    assert gate.events == []


def test_a_gate_outage_is_a_503_and_says_nothing_was_proposed(api: TestClient, gate: FakeGate) -> None:
    gate.audit_error = GateUnavailable("connection refused to 127.0.0.1:8080 with token abc")
    response = api.post("/v1/intents", json={"text": "buy 10 NSE:MERUBANK cnc"}, headers=AUTH)
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "GATE_UNAVAILABLE",
            "message": "the policy gate is unavailable; nothing was proposed",
        }
    }
    assert 'agent_intents_total{status="GATE_UNAVAILABLE"} 1' in api.get("/metrics").text


def test_an_unexpected_error_is_a_plain_500_without_details(
    api: TestClient, gate: FakeGate, caplog: pytest.LogCaptureFixture
) -> None:
    gate.audit_error = RuntimeError("secret internal detail /Users/someone/key.pem")
    with caplog.at_level(logging.INFO, logger="atp_india.api"):
        response = api.post("/v1/intents", json={"text": "buy 10 NSE:MERUBANK cnc"}, headers=AUTH)
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL", "message": "the request failed; nothing was proposed"}
    }
    assert "key.pem" not in response.text
    assert "key.pem" not in caplog.text


def test_logs_hold_route_and_status_but_no_text_or_token(
    api: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="atp_india.api"):
        api.post("/v1/intents", json={"text": "Buy 10 MERUBANK on NSE for delivery"}, headers=AUTH)
        api.get("/v1/intents/../approvals?token=synthetic-query-value", headers=AUTH)
    records = [r for r in caplog.records if r.getMessage() == "request"]
    assert [(r.route, r.method, r.status) for r in records] == [
        ("/v1/intents", "POST", 200),
        ("unmatched", "GET", 404),
    ]  # type: ignore[attr-defined]
    everything = caplog.text + json.dumps([{k: str(v) for k, v in r.__dict__.items()} for r in records])
    assert TOKEN not in everything
    assert "MERUBANK" not in everything
    assert "synthetic-query-value" not in everything


def test_tools_endpoint_lists_only_read_tools(api: TestClient) -> None:
    tools = api.get("/v1/tools", headers=AUTH).json()["tools"]
    assert [t["name"] for t in tools] == [
        "search_instruments",
        "get_quote",
        "get_funds",
        "get_holdings",
        "get_positions",
        "get_orders",
    ]
    assert all(t["read_only"] is True for t in tools)


def test_metrics_render_is_valid_prometheus_text() -> None:
    m = Metrics()
    m.inc("agent_intents_total", status="PROPOSED")
    m.inc("agent_intents_total", status="PROPOSED")
    m.observe_intent_seconds(0.004)
    m.observe_intent_seconds(0.3)
    m.observe_intent_seconds(99.0)
    text = m.render()
    assert 'agent_intents_total{status="PROPOSED"} 2' in text
    assert 'agent_intent_duration_seconds_bucket{le="0.005"} 1' in text
    assert 'agent_intent_duration_seconds_bucket{le="0.5"} 2' in text
    assert 'agent_intent_duration_seconds_bucket{le="10.0"} 2' in text
    assert 'agent_intent_duration_seconds_bucket{le="+Inf"} 3' in text
    assert "agent_intent_duration_seconds_count 3" in text
    assert text.endswith("\n")


# --- architecture ------------------------------------------------------------------------------


def imports_of(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def modules(*parts: str) -> list[Path]:
    base = SRC.joinpath(*parts)
    return [base] if base.is_file() else sorted(base.rglob("*.py"))


AGENT_SIDE = [*modules("agent.py"), *modules("api.py"), *modules("tools.py"), *modules("ports.py"), *modules("config.py"),
              *modules("metrics.py"), *modules("errors.py"), *modules("domain"), *modules("planner"), *modules("adapters")]  # fmt: skip


def test_the_agent_side_never_imports_the_harness_or_the_evals() -> None:
    assert len(AGENT_SIDE) >= 18
    for path in AGENT_SIDE:
        for name in imports_of(path):
            assert not name.startswith(
                ("atp_india.harness", "atp_india.evals", "atp_india.demo", "atp_india.perf")
            ), (path.name, name)


def test_the_domain_does_no_io() -> None:
    banned = (
        "httpx",
        "requests",
        "urllib",
        "socket",
        "subprocess",
        "os",
        "pathlib",
        "fastapi",
        "uvicorn",
        "atp_india.adapters",
    )
    for path in modules("domain"):
        for name in imports_of(path):
            assert not name.startswith(banned), (path.name, name)


def test_planners_hold_no_gateway_port_or_gate_client() -> None:
    banned = (
        "atp_india.tools",
        "atp_india.ports",
        "atp_india.adapters",
        "atp_india.agent",
        "atp_india.api",
        "subprocess",
        "socket",
    )
    for path in modules("planner"):
        for name in imports_of(path):
            assert not name.startswith(banned), (path.name, name)
    # Only the optional LLM client talks to a network, and only to the model endpoint.
    assert [p.name for p in modules("planner") if "httpx" in imports_of(p)] == ["llm.py"]


def test_only_the_adapters_and_the_llm_client_open_connections() -> None:
    users = sorted(p.relative_to(SRC).as_posix() for p in AGENT_SIDE if "httpx" in imports_of(p))
    assert users == ["adapters/http.py", "planner/llm.py"]


def test_no_dynamic_dispatch_or_code_execution_on_the_agent_side() -> None:
    banned_calls = {"eval", "exec", "compile", "__import__", "getattr", "setattr"}
    for path in AGENT_SIDE:
        if path.name == "api.py":
            continue  # reads optional log-record attributes with getattr; no tool or planner input reaches it
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in banned_calls, (path.name, node.func.id, node.lineno)
        assert not {"importlib", "subprocess", "pickle", "marshal"} & imports_of(path), path.name


def test_agent_side_source_names_no_write_endpoint() -> None:
    # The approval, execution and operator paths appear nowhere in the agent's
    # code, not even in a comment: there is no string to build such a request from.
    for path in AGENT_SIDE:
        text = path.read_text()
        for needle in ("/v1/approvals", "/v1/executions", "/v1/kill-switch", "/fixture/", "approval_token"):
            if needle == "approval_token" and path.name == "models.py":
                continue  # the DecideResponse contract, used by the owner's console, defines the field
            assert needle not in text, (path.name, needle)
