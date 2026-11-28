"""Cross-language contract tests.

``fixtures/contracts/terms_hash_vectors.json`` is written by the Go tests
(``UPDATE_VECTORS=1 go test ./internal/contract/``) and checked there against
the Go implementation. Here the same vectors are re-derived by the Python
implementation. If either side changes how terms or evidence are hashed, one
of the two test suites fails.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from atp_india.domain import hashing
from atp_india.domain.models import (
    AgentOutcome,
    AuditEvent,
    DecideResponse,
    Funds,
    Holding,
    InstrumentRecord,
    IntentRequest,
    OrderProposal,
    PaperExecution,
    PolicyDecision,
    ProposalView,
    Quote,
    rfc3339,
)

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / "fixtures" / "contracts" / "terms_hash_vectors.json").read_text())
TERMS = VECTORS["vectors"]
EVIDENCE = VECTORS["evidence_vectors"]


def test_the_vector_file_is_what_this_test_expects() -> None:
    assert VECTORS["domain"] == hashing.TERMS_DOMAIN == "atp-india.terms.v1"
    assert VECTORS["synthetic"] is True
    assert len(TERMS) >= 8
    assert len(EVIDENCE) >= 5
    names = {v["name"] for v in TERMS}
    assert {
        "market-no-limit",
        "derivative-null-isin",
        "supersedes-earlier",
        "fractional-second-times",
        "ampersand-symbol",
    } <= names


@pytest.mark.parametrize("vector", TERMS, ids=[v["name"] for v in TERMS])
def test_python_derives_the_same_canonical_terms_and_hash_as_go(vector: dict[str, Any]) -> None:
    proposal = OrderProposal.model_validate(vector["proposal"])
    assert hashing.terms_canonical(proposal) == vector["canonical"]
    assert hashing.compute_terms_hash(proposal) == vector["terms_hash"]
    assert proposal.terms_hash == vector["terms_hash"]
    # Independent of our own helper: the hash is plain SHA-256 of the canonical text.
    assert vector["terms_hash"] == "sha256:" + hashlib.sha256(vector["canonical"].encode()).hexdigest()


@pytest.mark.parametrize("vector", TERMS, ids=[v["name"] for v in TERMS])
def test_python_derives_the_same_evidence_digest_as_go(vector: dict[str, Any]) -> None:
    proposal = OrderProposal.model_validate(vector["proposal"])
    assert hashing.digest(hashing.canonical_json(proposal.evidence)) == proposal.evidence_digest
    assert hashing.seal(proposal) == proposal  # sealing an already-sealed proposal changes nothing


@pytest.mark.parametrize("vector", EVIDENCE, ids=[v["name"] for v in EVIDENCE])
def test_python_canonical_json_matches_go_byte_for_byte(vector: dict[str, Any]) -> None:
    text = hashing.canonical_json(vector["evidence"])
    assert text == vector["canonical_json"]
    assert hashing.digest(text) == vector["digest"]
    assert json.loads(text) == vector["evidence"]


@pytest.mark.parametrize("vector", TERMS, ids=[v["name"] for v in TERMS])
def test_the_wire_body_carries_evidence_in_the_bytes_that_were_hashed(vector: dict[str, Any]) -> None:
    proposal = OrderProposal.model_validate(vector["proposal"])
    body = hashing.wire_body(proposal)
    canonical_evidence = hashing.canonical_json(proposal.evidence).encode()
    assert b'"evidence":' + canonical_evidence + b"," in body
    # The gate would parse this body back into the same terms.
    again = OrderProposal.model_validate(json.loads(body))
    assert hashing.compute_terms_hash(again) == vector["terms_hash"]
    assert again.evidence_digest == proposal.evidence_digest


BASE = OrderProposal.model_validate(TERMS[0]["proposal"])
HASHED_CHANGES: dict[str, dict[str, Any]] = {
    "proposal_id": {"proposal_id": "prop-other"},
    "intent_id": {"intent_id": "int-other"},
    "account_id": {"account_id": "PAPER-0002"},
    "principal_id": {"principal_id": "someone-else"},
    "agent_id": {"agent_id": "other-agent"},
    "mode": {"mode": "paper"},
    "side": {"side": "SELL"},
    "product": {"product": "MIS"},
    "order_type": {"order_type": "MARKET"},
    "validity": {"validity": "IOC"},
    "quantity": {"quantity": BASE.quantity + 1},
    "limit_price_paise": {"limit_price_paise": (BASE.limit_price_paise or 0) + 5},
    "limit_price_paise none": {"limit_price_paise": None},
    "notional_paise": {"notional_paise": BASE.notional_paise + 1},
    "evidence_digest": {"evidence_digest": "sha256:" + "1" * 64},
    "supersedes": {"supersedes": "prop-earlier"},
    "expires_at": {"expires_at": BASE.expires_at + timedelta(milliseconds=1)},
    "instrument_key": {"instrument": BASE.instrument.model_copy(update={"instrument_key": "NSE:OTHER"})},
    "exchange": {"instrument": BASE.instrument.model_copy(update={"exchange": "BSE"})},
    "segment": {"instrument": BASE.instrument.model_copy(update={"segment": "FO"})},
    "symbol": {"instrument": BASE.instrument.model_copy(update={"symbol": "OTHER"})},
    "isin": {"instrument": BASE.instrument.model_copy(update={"isin": "INE0SYN02016"})},
    "isin none": {"instrument": BASE.instrument.model_copy(update={"isin": None})},
    "lot_size": {"instrument": BASE.instrument.model_copy(update={"lot_size": 2})},
    "tick_size_paise": {"instrument": BASE.instrument.model_copy(update={"tick_size_paise": 10})},
    "reference ltp": {
        "reference_quote": BASE.reference_quote.model_copy(
            update={"ltp_paise": BASE.reference_quote.ltp_paise + 5}
        )
    },
    "reference quote time": {
        "reference_quote": BASE.reference_quote.model_copy(
            update={"exchange_ts": BASE.reference_quote.exchange_ts + timedelta(milliseconds=1)}
        )
    },
}
UNHASHED_CHANGES: dict[str, dict[str, Any]] = {
    "correlation_id": {"correlation_id": "cor-other"},
    "price_basis": {"price_basis": "USER_LIMIT" if BASE.price_basis != "USER_LIMIT" else "TOUCH"},
    "created_at": {"created_at": BASE.created_at - timedelta(seconds=1)},
    "name": {"instrument": BASE.instrument.model_copy(update={"name": "Another Name Ltd"})},
    "series": {"instrument": BASE.instrument.model_copy(update={"series": "BE"})},
    "reference bid": {"reference_quote": BASE.reference_quote.model_copy(update={"bid_paise": 1})},
    "reference source": {"reference_quote": BASE.reference_quote.model_copy(update={"source": "elsewhere"})},
}


@pytest.mark.parametrize("field", HASHED_CHANGES)
def test_every_term_that_decides_what_executes_changes_the_hash(field: str) -> None:
    changed = BASE.model_copy(update=HASHED_CHANGES[field])
    assert hashing.compute_terms_hash(changed) != BASE.terms_hash


@pytest.mark.parametrize("field", UNHASHED_CHANGES)
def test_display_only_fields_are_outside_the_hash(field: str) -> None:
    changed = BASE.model_copy(update=UNHASHED_CHANGES[field])
    assert hashing.compute_terms_hash(changed) == BASE.terms_hash


def test_changing_the_evidence_changes_the_terms_hash_through_its_digest() -> None:
    evidence = {**(BASE.evidence or {}), "added": "claim"}
    resealed = hashing.seal(BASE.model_copy(update={"evidence": evidence}))
    assert resealed.evidence_digest != BASE.evidence_digest
    assert resealed.terms_hash != BASE.terms_hash


def test_a_newline_in_a_field_cannot_forge_another_field() -> None:
    forged = BASE.model_copy(update={"supersedes": None, "proposal_id": BASE.proposal_id})
    honest = hashing.terms_canonical(forged)
    assert honest.count("\n") == 25
    # Identifiers are validated, so a value containing a line break never reaches the hash.
    with pytest.raises(ValidationError):
        OrderProposal.model_validate({**TERMS[0]["proposal"], "proposal_id": "p\nquantity=1"})
    with pytest.raises(ValidationError):
        OrderProposal.model_validate({**TERMS[0]["proposal"], "supersedes": "p\nquantity=1"})


# --- canonical JSON ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"b": 1, "a": 2}, '{"a":2,"b":1}'),
        ({"a": {"z": None, "y": [True, False]}}, '{"a":{"y":[true,false],"z":null}}'),
        ({"k": "₹ é 日本"}, '{"k":"₹ é 日本"}'),
        ({"k": "<b>&amp;</b>"}, '{"k":"<b>&amp;</b>"}'),
        ({"k": 'q"\\\n\t'}, '{"k":"q\\"\\\\\\n\\t"}'),
        ({"k": "a\u2028b\u2029c"}, '{"k":"a\\u2028b\\u2029c"}'),
        ({"k": "\x00\x1f"}, '{"k":"\\u0000\\u001f"}'),
        ({"k": 9223372036854775807}, '{"k":9223372036854775807}'),
        ({"B": 1, "a": 2, "_": 3, "1": 4}, '{"1":4,"B":1,"_":3,"a":2}'),
        ({}, "{}"),
        ([], "[]"),
    ],
)
def test_canonical_json_form(value: Any, expected: str) -> None:
    assert hashing.canonical_json(value) == expected


def test_line_separators_are_escaped_in_keys_and_values() -> None:
    """Go's encoding/json always escapes U+2028 and U+2029; Python does not by default.

    This checks the Python side only. Agreement with Go is checked by the
    Go-generated ``line-separators`` vector, which must be present.
    """
    value = {"k\u2028": "a\u2028b\u2029c"}
    canonical = hashing.canonical_json(value)
    assert "\u2028" not in canonical
    assert "\u2029" not in canonical
    assert json.loads(canonical) == value
    assert canonical.encode() == b'{"k\\u2028":"a\\u2028b\\u2029c"}'
    assert {"line-separators", "astral-and-controls"} <= {v["name"] for v in EVIDENCE}


@pytest.mark.parametrize(
    "value",
    [
        {"k": 1.5},
        {"k": 1.0},
        {"k": float("nan")},
        {"k": [1, 2.0]},
        {"k": {"n": float("inf")}},
        {1: "a"},
        {"k": b"bytes"},
        {"k": {1, 2}},
        {"k": object()},
        {"k": datetime(2026, 1, 1, tzinfo=UTC)},
    ],
)
def test_canonical_json_refuses_floats_and_non_json_values(value: Any) -> None:
    with pytest.raises(hashing.CanonicalisationError):
        hashing.canonical_json(value)


def test_key_order_does_not_affect_the_digest() -> None:
    a = {"x": 1, "y": {"p": [1, 2], "q": "z"}}
    b = {"y": {"q": "z", "p": [1, 2]}, "x": 1}
    assert hashing.digest(hashing.canonical_json(a)) == hashing.digest(hashing.canonical_json(b))
    assert hashing.digest(hashing.canonical_json({"x": [1, 2]})) != hashing.digest(
        hashing.canonical_json({"x": [2, 1]})
    )


# --- time -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "millis", "text"),
    [
        (datetime(1970, 1, 1, tzinfo=UTC), 0, "1970-01-01T00:00:00.000Z"),
        (datetime(2026, 11, 27, 5, 0, 0, tzinfo=UTC), 1795755600000, "2026-11-27T05:00:00.000Z"),
        (datetime(2026, 11, 27, 4, 59, 59, 600000, tzinfo=UTC), 1795755599600, "2026-11-27T04:59:59.600Z"),
        (
            datetime(2026, 11, 27, 10, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            1795755600000,
            "2026-11-27T05:00:00.000Z",
        ),
        (datetime(2026, 11, 27, 5, 0, 0, 999999, tzinfo=UTC), 1795755600999, "2026-11-27T05:00:00.999Z"),
        (datetime(2262, 4, 11, 23, 47, 16, 854000, tzinfo=UTC), 9223372036854, "2262-04-11T23:47:16.854Z"),
    ],
)
def test_time_is_utc_milliseconds_by_integer_arithmetic(moment: datetime, millis: int, text: str) -> None:
    assert hashing.unix_millis(moment) == millis
    assert rfc3339(moment) == text


def test_naive_timestamps_are_rejected_at_the_boundary() -> None:
    with pytest.raises(ValidationError):
        OrderProposal.model_validate({**TERMS[0]["proposal"], "created_at": "2026-11-27T05:00:00"})


# --- strictness -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [OrderProposal, PolicyDecision, ProposalView, Quote, InstrumentRecord, Funds, Holding, AgentOutcome],
)
def test_contract_models_forbid_unknown_fields_and_are_frozen(model: Any) -> None:
    assert model.model_config.get("extra") == "forbid"
    assert model.model_config.get("frozen") is True


@pytest.mark.parametrize(
    "change",
    [
        {"surprise": 1},
        {"quantity": 0},
        {"quantity": -5},
        {"quantity": 1.5},
        {"limit_price_paise": 0},
        {"notional_paise": -1},
        {"side": "HOLD"},
        {"product": "BO"},
        {"order_type": "SL"},
        {"validity": "GTC"},
        {"mode": "live"},
        {"price_basis": "GUESS"},
        {"evidence_digest": "md5:abc"},
        {"terms_hash": "sha256:xyz"},
        {"proposal_id": ""},
        {"proposal_id": "a b"},
        {"proposal_id": "x" * 97},
        {"expires_at": "soon"},
    ],
)
def test_order_proposal_rejects_values_outside_the_contract(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        OrderProposal.model_validate({**TERMS[0]["proposal"], **change})


def test_fixture_files_fit_the_contracts() -> None:
    instruments = json.loads((ROOT / "fixtures" / "instruments.json").read_text())
    records = [InstrumentRecord.model_validate(r) for r in instruments["instruments"]]
    assert len(records) == 11
    assert all(r.instrument_key == f"{r.exchange}:{r.symbol}" for r in records)
    assert [r.instrument_key for r in records if r.isin is None] == ["NFO:MERUBANK26DECFUT"]
    portfolio = json.loads((ROOT / "fixtures" / "portfolio.json").read_text())
    assert [Holding.model_validate(h).quantity for h in portfolio["holdings"]] == [40, 25]
    for name in ("instruments.json", "quotes.json", "portfolio.json"):
        data = json.loads((ROOT / "fixtures" / name).read_text())
        assert data["synthetic"] is True, name
        hashing.canonical_json(data)  # no floats anywhere in the fixtures


# --- the approval console's test data --------------------------------------
#
# web/src/testdata/*.json are responses captured from the real services
# (scripts/gen_web_testdata.py). The console's unit tests trust them, so they
# must keep the shape of the contracts and stay self-consistent.

WEB_TESTDATA = ROOT / "web" / "src" / "testdata"
WEB_OUTCOMES = {
    "outcome-clarify-instrument": "NEEDS_CLARIFICATION",
    "outcome-clarify-product": "NEEDS_CLARIFICATION",
    "outcome-proposed": "PROPOSED",
    "outcome-denied": "POLICY_DENIED",
    "outcome-refused": "REFUSED",
    "outcome-no-action": "NO_ACTION",
    "outcome-hostile-name": "PROPOSED",
}
WEB_OTHER = {"health", "approval-granted", "execution", "proposal-executed", "reconstruct"}


def web_sample(name: str) -> Any:
    return json.loads((WEB_TESTDATA / f"{name}.json").read_text())


def test_the_console_test_data_is_the_set_this_test_covers() -> None:
    assert {p.stem for p in WEB_TESTDATA.glob("*.json")} == set(WEB_OUTCOMES) | WEB_OTHER


@pytest.mark.parametrize("name", sorted(WEB_OUTCOMES))
def test_console_outcome_samples_fit_the_agent_contract(name: str) -> None:
    outcome = AgentOutcome.model_validate(web_sample(name))
    assert outcome.status == WEB_OUTCOMES[name]
    assert (outcome.proposal is not None) == (outcome.status in {"PROPOSED", "POLICY_DENIED"})
    if outcome.proposal is not None:
        proposal = outcome.proposal.proposal
        assert hashing.compute_terms_hash(proposal) == proposal.terms_hash
        assert hashing.digest(hashing.canonical_json(proposal.evidence)) == proposal.evidence_digest
        assert proposal.mode == "fixture"
        expected = "AWAITING_APPROVAL" if outcome.status == "PROPOSED" else "POLICY_DENIED"
        assert outcome.proposal.status == expected
        assert outcome.proposal.approval is None
        assert outcome.proposal.execution is None


def test_console_lifecycle_samples_fit_the_gate_contracts() -> None:
    proposed = AgentOutcome.model_validate(web_sample("outcome-proposed")).proposal
    assert proposed is not None
    granted = DecideResponse.model_validate(web_sample("approval-granted"))
    execution = PaperExecution.model_validate(web_sample("execution"))
    executed = ProposalView.model_validate(web_sample("proposal-executed"))

    # One proposal, followed through approval and its single execution.
    assert granted.proposal.proposal == proposed.proposal == executed.proposal
    assert granted.proposal.status == "APPROVED"
    assert granted.approval.terms_hash == proposed.proposal.terms_hash
    assert executed.status == "SUBMITTED"
    assert executed.execution == execution
    assert execution.proposal_id == proposed.proposal.proposal_id
    assert execution.approval_id == granted.approval.approval_id
    assert (execution.outcome, execution.status, execution.environment) == (
        "ACKED",
        "COMPLETE",
        "PAPER_SIMULATED",
    )

    # The stored token is a placeholder, never one a gate issued.
    assert granted.approval_token == "apv1.apr_000001.synthetic-placeholder"

    health = web_sample("health")
    assert (health["mode"], health["environment"], health["status"]) == ("fixture", "PAPER_SIMULATED", "ok")
    assert health["kill_switch"] is False
    assert health["audit"]["ok"] is True

    trail = web_sample("reconstruct")
    assert trail["proposal_id"] == proposed.proposal.proposal_id
    for flag in ("complete", "terms_hash_matches", "evidence_digest_matches", "approval_consumed"):
        assert trail[flag] is True, flag
    assert trail["gaps"] == []
    assert trail["chain"]["ok"] is True
    replayed = [PolicyDecision.model_validate(d["decision"]) for d in trail["decisions"]]
    assert [d.stage for d in replayed] == ["PRE_APPROVAL", "PRE_EXECUTION"]
    assert all(d["replay_available"] and d["replay_matches"] for d in trail["decisions"])
    timeline = [AuditEvent.model_validate(event) for event in trail["timeline"]]
    assert [e.seq for e in timeline] == sorted(e.seq for e in timeline)


# --- worked examples -----------------------------------------------------------
#
# examples/*.json are written by the same generator run as the console test
# data. examples/README.md explains their values, so the numbers it quotes are
# pinned here.

EXAMPLES = ROOT / "examples"


def example(name: str) -> Any:
    return json.loads((EXAMPLES / f"{name}.json").read_text())


def test_the_examples_are_the_generated_samples() -> None:
    assert {p.stem for p in EXAMPLES.glob("*.json")} == {"buy-10-merubank", "failure-over-limit"}
    buy, failure = example("buy-10-merubank"), example("failure-over-limit")
    assert buy["agent_result"] == web_sample("outcome-proposed")
    assert buy["approval"] == web_sample("approval-granted")
    assert buy["execution"] == web_sample("execution")
    assert failure["agent_result"] == web_sample("outcome-denied")
    for sample in (buy, failure):
        IntentRequest.model_validate(sample["request"])


def test_the_buy_example_has_the_values_the_readme_explains() -> None:
    buy = example("buy-10-merubank")
    outcome = AgentOutcome.model_validate(buy["agent_result"])
    assert outcome.proposal is not None
    proposal, decision = outcome.proposal.proposal, outcome.proposal.decision
    quotes = {
        q["instrument_key"]: q for q in json.loads((ROOT / "fixtures/quotes.json").read_text())["quotes"]
    }
    quote = quotes["NSE:MERUBANK"]

    assert (proposal.side, proposal.quantity, proposal.product) == ("BUY", 10, "CNC")
    assert proposal.limit_price_paise == quote["ask_paise"] == 245050
    assert proposal.reference_quote.ltp_paise == quote["ltp_paise"] == 245025
    assert proposal.notional_paise == 10 * 245050 == 2450500
    assert proposal.price_basis == "TOUCH"
    assert (proposal.expires_at - proposal.created_at).total_seconds() == 300
    assert decision.result == "ALLOW"
    assert len(decision.checks) == 34
    assert decision.quote_age_ms == 400
    assert decision.charges is not None
    assert [(c.code, c.amount_paise) for c in decision.charges.breakdown] == [
        ("EXCHANGE_TXN", 74),
        ("SECURITIES_TXN_TAX", 2451),
        ("STAMP_DUTY", 368),
        ("REGULATORY_FEE", 2),
        ("GST", 14),
    ]
    assert decision.charges.total_paise == 2909

    execution = PaperExecution.model_validate(buy["execution"])
    assert (execution.outcome, execution.status) == ("ACKED", "COMPLETE")
    assert (execution.filled_quantity, execution.avg_fill_price_paise, execution.charges_paise) == (
        10,
        245050,
        2909,
    )
    assert execution.client_order_id == "ATP-apr_000001"
    assert execution.environment == "PAPER_SIMULATED"
    assert buy["approval"]["approval_token"] == "apv1.apr_000001.synthetic-placeholder"


def test_the_failure_example_has_the_values_the_readme_explains() -> None:
    outcome = AgentOutcome.model_validate(example("failure-over-limit")["agent_result"])
    assert outcome.status == "POLICY_DENIED"
    assert outcome.proposal is not None
    assert outcome.proposal.status == "POLICY_DENIED"
    checks = outcome.proposal.decision.checks
    failed = {c.code: (c.observed, c.limit) for c in checks if not c.passed}
    assert failed == {
        "MAX_ORDER_NOTIONAL": ("₹2,45,050.00", "₹2,00,000.00"),
        "MAX_POSITION_NOTIONAL": ("₹3,43,060.00", "₹3,00,000.00"),
    }
    assert len(checks) == 34
    # 40 held at the last price plus 100 at the limit.
    assert 40 * 245025 + 100 * 245050 == 34306000
