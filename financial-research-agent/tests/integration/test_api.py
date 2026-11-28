"""The HTTP API through FastAPI's in-process test client. No sockets are opened."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from research_agent.api import create_app
from research_agent.container import Container, build_container

from ..conftest import settings_for

AS_OF = "2025-06-30T18:00:00+05:30"
BRIEF = {
    "issuer": "NSE:ZENFIX",
    "as_of": AS_OF,
    "periods": ["Q4 FY2024-25", "FY2024-25"],
    "topics": ["dividend"],
}


@pytest.fixture(scope="module")
def client(corpus: Container) -> TestClient:
    return TestClient(create_app(corpus), raise_server_exceptions=False)


def error(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    assert {"code", "message", "correlation_id"} <= set(body["error"])
    return body["error"]


def test_health_reports_mode_and_store_state(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["mode"] == "fixture"
    assert body["documents"] == {"available": 9, "inaccessible": 1}
    assert body["last_ingestion_run"]["status"] == "completed_with_errors"


def test_every_response_carries_a_correlation_id(client: TestClient) -> None:
    generated = client.get("/health").headers["x-correlation-id"]
    assert len(generated) == 16
    assert (
        client.get("/health", headers={"X-Correlation-ID": "trace-12345678"}).headers["x-correlation-id"]
        == "trace-12345678"
    )
    hostile = client.get("/health", headers={"X-Correlation-ID": "bad id\twith spaces"})
    assert hostile.headers["x-correlation-id"] != "bad id\twith spaces"
    failed = client.get("/v1/briefs/brf_missing", headers={"X-Correlation-ID": "trace-abcdefgh"})
    assert error(failed)["correlation_id"] == "trace-abcdefgh"


def test_sources_show_real_exchanges_as_disabled(client: TestClient) -> None:
    sources = {s["source_id"]: s for s in client.get("/v1/sources").json()["sources"]}
    assert sources["nse-corporate-filings"]["access"] == "disabled"
    assert sources["bse-corporate-filings"]["access"] == "disabled"
    assert sources["fixture-nse-filings"]["access"] == "fixture"


def test_brief_round_trip_json_and_markdown(client: TestClient) -> None:
    created = client.post("/v1/briefs", json=BRIEF)
    assert created.status_code == 200
    brief = created.json()
    assert brief["schema_version"] == 1
    assert brief["mode"] == "fixture"
    numeric = [c for c in brief["claims"] if c["value"] is not None]
    assert numeric
    assert all(c["evidence_ids"] and isinstance(c["value"], str) for c in numeric)
    assert all(e in brief["evidence"] for c in brief["claims"] for e in c["evidence_ids"])

    fetched = client.get(f"/v1/briefs/{brief['brief_id']}")
    assert fetched.json() == brief
    assert client.post("/v1/briefs", json=BRIEF).json()["brief_id"] == brief["brief_id"]

    markdown = client.get(f"/v1/briefs/{brief['brief_id']}/markdown")
    assert markdown.status_code == 200
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert "not investment advice" in markdown.text
    assert "[E1]" in markdown.text


def test_evidence_is_point_in_time(client: TestClient) -> None:
    brief = client.post("/v1/briefs", json=BRIEF).json()
    evidence_id, item = next(
        (k, v) for k, v in brief["evidence"].items() if v["version_id"] == "zenfix-results-fy2025-q4@2"
    )
    assert client.get(f"/v1/evidence/{evidence_id}").json() == item
    visible = client.get(f"/v1/evidence/{evidence_id}", params={"as_of": AS_OF})
    assert visible.status_code == 200
    hidden = client.get(f"/v1/evidence/{evidence_id}", params={"as_of": "2025-05-31T18:00:00+05:30"})
    assert hidden.status_code == 404
    assert error(hidden)["code"] == "not_found"


def test_documents_and_facts_respect_as_of(client: TestClient) -> None:
    early = client.get(
        "/v1/documents", params={"issuer": "NSE:ZENFIX", "as_of": "2025-05-31T18:00:00+05:30"}
    ).json()
    assert "zenfix-results-fy2025-q4@2" not in {d["version_id"] for d in early}
    late = client.get(
        "/v1/documents", params={"issuer": "NSE:ZENFIX", "as_of": "2025-12-31T18:00:00+05:30"}
    ).json()
    assert {"zenfix-results-fy2025-q4@2", "zenfix-results-fy2026-q1@1"} <= {d["version_id"] for d in late}

    params = {
        "issuer": "NSE:ZENFIX",
        "metric": "net_profit",
        "period": "Q4 FY2024-25",
        "basis": "consolidated",
    }
    before = client.get("/v1/facts", params={**params, "as_of": "2025-05-31T18:00:00+05:30"}).json()
    after = client.get("/v1/facts", params={**params, "as_of": AS_OF}).json()
    assert {f["value"] for f in before} == {"1443059000"}
    assert {f["value"] for f in after} == {"1401799000"}
    assert {f["version_id"] for f in after} == {"zenfix-results-fy2025-q4@2"}


def test_search_is_point_in_time(client: TestClient) -> None:
    query = {"query": "record order book export contracts", "issuer": "NSE:ZENFIX", "k": 10}
    before = client.post("/v1/search", json={**query, "as_of": AS_OF}).json()
    assert "zenfix-results-fy2026-q1@1" not in {h["evidence"]["version_id"] for h in before["hits"]}
    after = client.post("/v1/search", json={**query, "as_of": "2025-09-30T18:00:00+05:30"}).json()
    assert after["hits"][0]["evidence"]["version_id"] == "zenfix-results-fy2026-q1@1"


def test_issuer_resolution_and_ambiguity(client: TestClient) -> None:
    assert (
        client.get("/v1/issuers", params={"identifier": "NSE:ZENFIX", "on": "2025-06-30"}).json()["issuer_id"]
        == "iss-zenfix"
    )
    ambiguous = client.get("/v1/issuers", params={"identifier": "NILSAMP", "on": "2025-06-30"})
    assert ambiguous.status_code == 409
    body = error(ambiguous)
    assert body["code"] == "ambiguous_instrument"
    assert body["details"]["candidates"] == ["BSE:NILSAMP", "NSE:NILSAMP"]


@pytest.mark.parametrize(
    ("payload", "status", "code"),
    [
        ({**BRIEF, "issuer": "NSE:NOPE"}, 404, "not_found"),
        ({**BRIEF, "issuer": "NILSAMP"}, 409, "ambiguous_instrument"),
        ({**BRIEF, "periods": ["Q9 FY25"]}, 400, "invalid_input"),
        ({**BRIEF, "periods": []}, 400, "invalid_input"),
        ({**BRIEF, "as_of": "2025-06-30T18:00:00"}, 400, "invalid_input"),
        ({**BRIEF, "as_of": "yesterday"}, 400, "invalid_input"),
        ({**BRIEF, "metrics": ["ebitda"]}, 400, "invalid_input"),
        ({**BRIEF, "basis": "unknown"}, 400, "invalid_input"),
        ({**BRIEF, "mode": "live"}, 400, "invalid_input"),
        ({**BRIEF, "topics": ["x"] * 6}, 400, "invalid_input"),
        ({"issuer": "NSE:ZENFIX"}, 400, "invalid_input"),
    ],
)
def test_bad_brief_requests_get_a_stable_error_envelope(
    client: TestClient, payload: dict, status: int, code: str
) -> None:
    response = client.post("/v1/briefs", json=payload)
    assert response.status_code == status
    assert error(response)["code"] == code


def test_malformed_bodies_and_unknown_routes(client: TestClient) -> None:
    malformed = client.post("/v1/briefs", content=b"{not json", headers={"content-type": "application/json"})
    assert malformed.status_code == 400
    assert error(malformed)["code"] == "invalid_input"
    assert client.get("/v1/briefs/brf_missing").status_code == 404
    assert client.get("/v1/evidence/ev_missing").status_code == 404
    assert client.post("/v1/search", json={"query": "", "as_of": AS_OF}).status_code == 400
    assert client.post("/v1/search", json={"query": "x", "as_of": AS_OF, "k": 500}).status_code == 400
    assert client.get("/v1/ingestion-runs", params={"limit": 0}).status_code == 400


def test_ingestion_is_not_exposed_over_http(client: TestClient) -> None:
    paths = {route.path for route in client.app.routes}
    assert not any("ingest" in path and path != "/v1/ingestion-runs" for path in paths)
    assert client.post("/v1/ingestion-runs").status_code == 405


def test_runs_and_counters_are_observable(client: TestClient) -> None:
    client.post("/v1/briefs", json=BRIEF)
    runs = client.get("/v1/ingestion-runs").json()
    assert runs[0]["counts"] == {"ingested": 9, "unchanged": 0, "inaccessible": 1, "rejected": 1}
    counters = client.get("/v1/metrics").json()["counters"]
    assert counters["ingest_runs"] >= 1
    assert counters["briefs_built"] >= 1
    assert counters["ingest_documents_inaccessible"] == 1


def test_an_uninitialised_store_is_a_503_not_a_stack_trace(tmp_path) -> None:
    box = build_container(settings_for(tmp_path / "research.sqlite"))
    client = TestClient(create_app(box), raise_server_exceptions=False)
    box.store.reset()
    response = client.post("/v1/briefs", json=BRIEF)
    assert response.status_code == 503
    assert error(response)["code"] == "storage_unavailable"
    assert "Traceback" not in response.text
    assert str(tmp_path) not in response.text
