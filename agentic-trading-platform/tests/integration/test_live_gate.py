"""Python against a real policy-gate process on a loopback port.

These check the seam between the two implementations: that every answer the
gate gives parses into the strict Python contracts, that the agent API works
end to end over real HTTP adapters, and that hashes computed on one side are
accepted on the other.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from atp_india.api import create_app
from atp_india.config import load
from atp_india.domain.hashing import canonical_json, compute_terms_hash, digest, seal, wire_body
from atp_india.domain.models import (
    AuditEvent,
    BrokerEnvelope,
    Funds,
    Holding,
    OrderProposal,
    Position,
    Quote,
    SearchResult,
    VenueOrder,
)
from atp_india.errors import GateError, GateUnavailable, ToolUnavailable
from atp_india.harness.console import FixtureAdmin, HumanConsole, raw_request
from atp_india.harness.gate_process import ADMIN_TOKEN, AGENT_TOKEN, APPROVER_TOKEN, GateProcess
from atp_india.harness.world import World

pytestmark = pytest.mark.integration

API_TOKEN = "integration-test-api-token"
AUTH = {"Authorization": f"Bearer {API_TOKEN}"}
CLEAN = "Buy 10 NSE:MERUBANK CNC"


def api_for(world: World) -> TestClient:
    env = {"ATP_GATE_URL": world.url, "GATE_AGENT_TOKEN": AGENT_TOKEN, "ATP_API_TOKEN": API_TOKEN}
    return TestClient(create_app(load(env.get)), raise_server_exceptions=False)


# --- read tools ---------------------------------------------------------------------------


def test_every_read_tool_answer_fits_the_strict_contracts(world: World) -> None:
    b = world.broker
    search = b.search_instruments("MERUBANK", None)
    rows = TypeAdapter(list[SearchResult]).validate_python(search.data)
    assert [(r.instrument_key, r.match_type) for r in rows] == [
        ("BSE:MERUBANK", "EXACT_SYMBOL"),
        ("NSE:MERUBANK", "EXACT_SYMBOL"),
        ("NFO:MERUBANK26DECFUT", "SYMBOL_PREFIX"),
    ]
    assert rows[2].isin is None
    quote = Quote.model_validate(b.get_quote("NSE:MERUBANK").data)
    assert (quote.bid_paise, quote.ask_paise, quote.ltp_paise, quote.synthetic) == (
        245000,
        245050,
        245025,
        True,
    )
    assert quote.exchange_ts < quote.received_at  # two timestamps, never merged
    funds = Funds.model_validate(b.get_funds().data)
    assert funds.available_paise == funds.cash_paise - funds.blocked_paise == 50_000_000
    holdings = TypeAdapter(list[Holding]).validate_python(b.get_holdings().data)
    assert {h.isin: h.quantity for h in holdings} == {"INE0SYN01018": 40, "INE0SYN05019": 25}
    assert TypeAdapter(list[Position]).validate_python(b.get_positions().data) == []
    assert TypeAdapter(list[VenueOrder]).validate_python(b.get_orders().data) == []
    for envelope in (search, b.get_funds()):
        assert isinstance(envelope, BrokerEnvelope)
        assert (envelope.schema_version, envelope.partial) == ("1.0", False)
        assert envelope.source.startswith("fixture:")


def test_search_matches_the_fake_used_by_the_unit_tests(world: World) -> None:
    """The unit tests' FakeBroker re-implements search; keep it honest against the real venue."""
    from fakes import FakeBroker

    fake = FakeBroker()
    for query, exchange in [
        ("MERUBANK", None), ("merubank", "NSE"), ("NSE:MERUBANK", None), ("MERU", None), ("Meru Bank", None),
        ("bank", None), ("ZZZZ", None), ("PROMPTINJ", "NSE"), ("MERUBANK", "NFO"), ("ltd", None), (" nilainfo ", None),
    ]:  # fmt: skip
        real = world.broker.search_instruments(query, exchange).data
        assert fake.search_instruments(query, exchange).data == real, (query, exchange)
    # Timestamps are compared as instants: the two sides print fractions differently.
    for key in ("NSE:MERUBANK", "BSE:MERUBANK", "NSE:NILAINFO", "NFO:MERUBANK26DECFUT", "NSE:PROMPTINJ"):
        real_quote = Quote.model_validate(world.broker.get_quote(key).data)
        assert Quote.model_validate(fake.get_quote(key).data) == real_quote, key
    assert fake.get_funds().data == world.broker.get_funds().data
    assert fake.get_holdings().data == world.broker.get_holdings().data


def test_unknown_instruments_and_missing_quotes_are_errors_not_empty_data(world: World) -> None:
    assert world.broker.search_instruments("ZZZZ", None).data == []
    for key in ("NSE:NOSUCH", "NSE:GANGAFIN"):
        with pytest.raises(ToolUnavailable) as info:
            world.broker.get_quote(key)
        assert info.value.code == "NOT_FOUND"


def test_quotes_follow_the_gate_clock_and_keep_both_timestamps(world: World) -> None:
    before = Quote.model_validate(world.broker.get_quote("NSE:MERUBANK").data)
    now = world.gate.time().now
    assert (now - before.exchange_ts).total_seconds() == pytest.approx(0.4)
    assert (before.received_at - before.exchange_ts).total_seconds() == pytest.approx(0.12)
    world.admin.advance(30)
    after = Quote.model_validate(world.broker.get_quote("NSE:MERUBANK").data)
    assert (after.exchange_ts - before.exchange_ts).total_seconds() == 30
    world.admin.faults(freeze_quotes=True)
    world.admin.advance(30)
    frozen = Quote.model_validate(world.broker.get_quote("NSE:MERUBANK").data)
    assert frozen.exchange_ts == after.exchange_ts  # a stale quote keeps its old exchange time


# --- hashing across the two implementations ----------------------------------------------------


def test_a_proposal_sealed_in_python_is_accepted_and_echoed_unchanged_by_the_gate(world: World) -> None:
    out = world.ask("Buy 10 MERUBANK on NSE for delivery at 2450.50")
    assert out.proposal is not None
    echoed = out.proposal.proposal
    assert compute_terms_hash(echoed) == echoed.terms_hash
    assert digest(canonical_json(echoed.evidence)) == echoed.evidence_digest
    assert echoed.evidence is not None
    assert echoed.evidence["request_text"] == "Buy 10 MERUBANK on NSE for delivery at 2450.50"
    stored = world.owner.proposal(echoed.proposal_id).proposal
    assert stored == echoed


@pytest.mark.parametrize(
    "text",
    [
        "₹ rupee sign, नमस्ते, 日本語, emoji 😀",
        'quotes " and \\ backslash and <b>markup</b> & ampersand',
        "line separators \u2028 and \u2029 and a tab\tand a newline\n",
        "controls \x01\x1f\x7f",
    ],
)
def test_evidence_with_awkward_text_hashes_the_same_on_both_sides(world: World, text: str) -> None:
    base = world.ask(CLEAN).proposal
    assert base is not None
    world.admin.advance(61)
    proposal = seal(
        base.proposal.model_copy(
            update={
                "proposal_id": "prop-awkward",
                "evidence": {
                    **(base.proposal.evidence or {}),
                    "note": text,
                    "nested": {"z": [text], "a": None},
                },
            }
        )
    )
    status, body = raw_request(world.url, "POST", "/v1/proposals", AGENT_TOKEN, content=wire_body(proposal))
    assert status == 200, body
    assert body["proposal"]["evidence_digest"] == proposal.evidence_digest
    assert body["proposal"]["evidence"]["note"] == text
    assert world.owner.reconstruct("prop-awkward")["evidence_digest_matches"] is True


@pytest.mark.parametrize(
    ("mutate", "status", "code"),
    [
        (lambda p: p.model_copy(update={"quantity": p.quantity + 1}), 422, "NOTIONAL_MISMATCH"),
        (
            lambda p: p.model_copy(update={"quantity": 11, "notional_paise": 11 * p.limit_price_paise}),
            422,
            "TERMS_HASH_MISMATCH",
        ),
        (lambda p: p.model_copy(update={"evidence": {"swapped": True}}), 422, "EVIDENCE_DIGEST_MISMATCH"),
        (lambda p: seal(p.model_copy(update={"agent_id": "another-agent"})), 403, "AGENT_MISMATCH"),
        (lambda p: seal(p.model_copy(update={"account_id": "PAPER-0002"})), 403, "ACCOUNT_MISMATCH"),
        (lambda p: seal(p.model_copy(update={"principal_id": "someone-else"})), 403, "ACCOUNT_MISMATCH"),
    ],
)
def test_the_gate_rejects_a_proposal_whose_parts_do_not_agree(
    world: World, mutate: Any, status: int, code: str
) -> None:
    base = world.ask(CLEAN).proposal
    assert base is not None
    forged: OrderProposal = mutate(base.proposal.model_copy(update={"proposal_id": "prop-forged"}))
    got, body = raw_request(world.url, "POST", "/v1/proposals", AGENT_TOKEN, content=wire_body(forged))
    assert (got, body["error"]["code"]) == (status, code)
    assert [p.proposal_id for p in world.owner.proposals()] == [base.proposal_id]


# --- the agent API over real adapters ------------------------------------------------------------


def test_agent_api_end_to_end_then_the_owner_approves_and_executes(world: World) -> None:
    api = api_for(world)
    first = api.post("/v1/intents", json={"text": "Buy 10 shares of MERUBANK"}, headers=AUTH).json()
    assert first["status"] == "NEEDS_CLARIFICATION"
    assert [o["value"] for o in first["clarification"]["options"]] == ["BSE:MERUBANK", "NSE:MERUBANK"]

    body = {
        "text": "Buy 10 shares of MERUBANK",
        "selections": {"instrument_key": "NSE:MERUBANK", "product": "CNC"},
    }
    response = api.post("/v1/intents", json=body, headers=AUTH)
    assert response.status_code == 200
    out = response.json()
    assert out["status"] == "PROPOSED"
    proposal = out["proposal"]["proposal"]
    assert (proposal["quantity"], proposal["limit_price_paise"], proposal["notional_paise"]) == (
        10,
        245050,
        2450500,
    )
    assert out["proposal"]["decision"]["result"] == "ALLOW"
    assert out["proposal"]["decision"]["charges"]["total_paise"] == 2909
    assert "₹29.09" in out["summary"]

    # The approval and the order happen elsewhere, with the owner's credential.
    view = world.owner.proposal(proposal["proposal_id"])
    grant = world.owner.approve(view)
    assert grant.approval_token is not None
    done = world.owner.execute(view.proposal_id, grant.approval_token, view.terms_hash)
    assert (done.outcome, done.status, done.filled_quantity, done.avg_fill_price_paise, done.charges_paise) == (
        "ACKED", "COMPLETE", 10, 245050, 2909,
    )  # fmt: skip
    assert done.environment == "PAPER_SIMULATED"
    orders = TypeAdapter(list[VenueOrder]).validate_python(world.owner.orders())
    assert [(o.client_order_id, o.quantity, o.status) for o in orders] == [
        (done.client_order_id, 10, "COMPLETE")
    ]
    holdings = {h["isin"]: h["quantity"] for h in world.broker.get_holdings().data}
    assert holdings["INE0SYN01018"] == 50  # 40 + 10 bought
    funds = Funds.model_validate(world.broker.get_funds().data)
    assert funds.cash_paise == 50_000_000 - 2_450_500 - 2909

    events = world.owner.audit_events(correlation_id=out["correlation_id"])
    assert all(isinstance(e, AuditEvent) for e in events)
    assert [e.seq for e in events] == sorted(e.seq for e in events)
    assert {e.actor for e in events} == {"atp-agent", "gate", "demo-user"}


def test_agent_api_reports_a_gate_outage_as_503(world: World) -> None:
    api = api_for(world)
    assert api.post("/v1/intents", json={"text": CLEAN}, headers=AUTH).json()["status"] == "PROPOSED"
    world.gate_process.stop()
    response = api.post("/v1/intents", json={"text": "Buy 11 NSE:MERUBANK CNC"}, headers=AUTH)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "GATE_UNAVAILABLE"
    assert "nothing was proposed" in response.json()["error"]["message"]


def test_a_wrong_agent_credential_cannot_even_audit(world: World) -> None:
    env = {
        "ATP_GATE_URL": world.url,
        "GATE_AGENT_TOKEN": "test-not-the-agent-token",
        "ATP_API_TOKEN": API_TOKEN,
    }
    api = TestClient(create_app(load(env.get)), raise_server_exceptions=False)
    response = api.post("/v1/intents", json={"text": CLEAN}, headers=AUTH)
    assert response.status_code in {502, 503}
    assert world.owner.proposals() == []


def test_the_agent_sees_a_degraded_gate_as_unavailable(world: World) -> None:
    api = api_for(world)
    assert api.post("/v1/intents", json={"text": CLEAN}, headers=AUTH).json()["status"] == "PROPOSED"
    path = world.gate_process.data_dir / "state" / "audit.jsonl"
    path.write_text(path.read_text().replace('"quantity":10', '"quantity":99', 1))
    assert world.owner.audit_verify()["ok"] is False
    response = api.post("/v1/intents", json={"text": "Buy 11 NSE:MERUBANK CNC"}, headers=AUTH)
    assert response.status_code in {502, 503}
    assert len(world.owner.proposals()) == 1


# --- harness -------------------------------------------------------------------------------------


def test_gate_refuses_to_start_in_any_mode_but_fixture(tmp_path: Any) -> None:
    from atp_india.harness.gate_process import GateStartError

    for mode in ("live", "paper", "sandbox", "production"):
        (tmp_path / mode).mkdir()
        gate = GateProcess(data_dir=tmp_path / mode, extra_env={"TRADING_MODE": mode})
        with pytest.raises(GateStartError) as info:
            gate.start()
        assert "exited with code" in str(info.value)
        gate.stop()


def test_each_credential_is_limited_to_its_role(world: World) -> None:
    view = world.ask(CLEAN).proposal
    assert view is not None
    decide = {"proposal_id": view.proposal_id, "terms_hash": view.terms_hash, "decision": "APPROVE"}
    matrix = [
        (AGENT_TOKEN, "POST", "/v1/approvals", decide, 403),
        (ADMIN_TOKEN, "POST", "/v1/approvals", decide, 403),
        (APPROVER_TOKEN, "POST", "/fixture/v1/reset", {}, 403),
        (APPROVER_TOKEN, "POST", "/fixture/v1/faults", {"freeze_quotes": True}, 403),
        (AGENT_TOKEN, "POST", "/fixture/v1/clock/advance", {"seconds": 5}, 403),
        (ADMIN_TOKEN, "POST", "/v1/proposals", {}, 403),
        (APPROVER_TOKEN, "POST", "/v1/proposals", {}, 403),
        ("wrong-token-entirely", "GET", "/v1/proposals", None, 401),
        (None, "GET", "/sandbox/v1/funds", None, 401),
        (AGENT_TOKEN, "GET", "/sandbox/v1/funds", None, 200),
        (APPROVER_TOKEN, "POST", "/v1/approvals", decide, 200),
    ]
    for token, method, path, body, expected in matrix:
        status, payload = raw_request(world.url, method, path, token, body)
        assert status == expected, (token, method, path, payload)


def test_admin_and_owner_clients_work_and_reset_restores_the_fixture(world: World) -> None:
    view = world.ask(CLEAN).proposal
    assert view is not None
    grant = world.owner.approve(view)
    world.owner.execute(view.proposal_id, grant.approval_token or "", view.terms_hash)
    assert len(world.owner.orders()) == 1
    health = world.admin.reset()
    assert (health["proposals"], health["approvals"], health["executions"]) == (0, 0, 0)
    assert world.owner.orders() == []
    assert world.owner.proposals() == []
    with pytest.raises(ValueError, match="unknown faults"):
        world.admin.faults(make_everything_pass=True)
    with pytest.raises(GateError) as info:
        world.admin.advance(-5)
    assert info.value.code == "INVALID_FIXTURE_CHANGE"


def test_console_clients_report_an_unreachable_gate() -> None:
    owner = HumanConsole("http://127.0.0.1:9", APPROVER_TOKEN, timeout=0.5)
    admin = FixtureAdmin("http://127.0.0.1:9", ADMIN_TOKEN, timeout=0.5)
    with pytest.raises(GateUnavailable):
        owner.proposals()
    with pytest.raises(GateUnavailable):
        admin.reset()


def test_gate_health_and_metrics_are_readable_without_credentials(world: World) -> None:
    world.ask(CLEAN)
    health = httpx.get(f"{world.url}/healthz", trust_env=False).json()
    assert (health["status"], health["mode"], health["environment"], health["clock_kind"]) == (
        "ok",
        "fixture",
        "PAPER_SIMULATED",
        "fixture-frozen",
    )
    assert health["audit"]["ok"] is True
    metrics = httpx.get(f"{world.url}/metrics", trust_env=False).text
    assert "gate_proposals_total" in metrics
    for secret in (AGENT_TOKEN, APPROVER_TOKEN, ADMIN_TOKEN):
        assert secret not in metrics
        assert secret not in json.dumps(health)
        assert secret not in world.gate_process.log_text()
