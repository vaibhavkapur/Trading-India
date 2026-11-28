"""Ingestion against a real SQLite store: idempotency, restart, immutability and failure handling."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

import pytest

from research_agent.container import Container, build_container
from research_agent.domain.errors import ErrorCode, ResearchError
from research_agent.domain.models import BriefRequest

from ..conftest import entry, only

ZENFIX_REQUEST = BriefRequest(
    issuer="NSE:ZENFIX", as_of="2025-06-30T18:00:00+05:30", periods=["Q4 FY2024-25", "FY2024-25"]
)


def row_counts(box: Container) -> dict[str, Any]:
    stats = box.store.stats()
    return {name: stats[name] for name in ("documents", "facts", "chunks")}


def outcomes(report) -> dict[str, tuple[str, Any]]:
    return {o.version_id: (o.outcome, o.code) for o in report.outcomes}


def test_first_run_ingests_and_a_rerun_changes_nothing(empty_box: Container) -> None:
    first = empty_box.ingestion.ingest(empty_box.settings.manifest)
    assert first.status == "completed_with_errors"
    assert first.counts == {"ingested": 9, "unchanged": 0, "inaccessible": 1, "rejected": 1}
    stored = row_counts(empty_box)
    assert stored == {"documents": {"available": 9, "inaccessible": 1}, "facts": 545, "chunks": 193}

    second = empty_box.ingestion.ingest(empty_box.settings.manifest)
    assert second.counts == {"ingested": 0, "unchanged": 10, "inaccessible": 0, "rejected": 1}
    assert row_counts(empty_box) == stored, "a duplicate delivery must not add rows"
    assert second.manifest_hash == first.manifest_hash
    assert second.run_id != first.run_id
    assert [r["run_id"] for r in empty_box.store.list_runs()] == [second.run_id, first.run_id]


def test_state_survives_a_restart_and_briefs_are_reproducible(empty_box: Container) -> None:
    empty_box.ingestion.ingest(empty_box.settings.manifest)
    before = empty_box.briefs.build(ZENFIX_REQUEST)

    restarted = build_container(empty_box.settings)  # a new process would see exactly this
    restarted.store.initialize()
    after = restarted.briefs.build(ZENFIX_REQUEST)
    assert after.brief_id == before.brief_id
    assert after == before
    assert restarted.briefs.get(before.brief_id) == before


def test_a_rejected_source_and_an_inaccessible_document_are_reported_per_document(
    empty_box: Container,
) -> None:
    report = empty_box.ingestion.ingest(empty_box.settings.manifest)
    result = outcomes(report)
    assert result["nilsamp-mirror-fy2025-q4@1"] == ("rejected", "source_not_allowlisted")
    assert result["kavdemo-results-fy2026-q1@1"] == ("inaccessible", "http_403")
    assert empty_box.store.get_document("nilsamp-mirror-fy2025-q4@1") is None, (
        "rejected input leaves no trace"
    )
    blocked = empty_box.store.get_document("kavdemo-results-fy2026-q1@1")
    assert blocked is not None
    assert blocked.status == "inaccessible"
    assert blocked.hash is None
    assert empty_box.store.get_content("kavdemo-results-fy2026-q1@1") is None
    assert empty_box.store.facts_for_versions(["kavdemo-results-fy2026-q1@1"]) == []
    counters = empty_box.store.counters()
    assert counters["ingest_documents_rejected"] == 1
    assert counters["ingest_rejected_source_not_allowlisted"] == 1
    assert counters["ingest_inaccessible_http_403"] == 1


def test_an_unsupported_media_type_is_kept_with_provenance_but_yields_no_facts(empty_box: Container) -> None:
    empty_box.ingestion.ingest(empty_box.settings.manifest)
    report = empty_box.store.get_document("zenfix-annual-report-fy2025@1")
    assert report is not None
    assert report.status == "available"
    assert report.parse_status == "unparsed"
    assert [d.code for d in report.diagnostics] == ["unsupported_media_type"]
    assert empty_box.store.facts_for_versions([report.version_id]) == []


def test_stored_revisions_are_immutable(empty_box: Container, corpus_copy: Callable[..., Path]) -> None:
    empty_box.ingestion.ingest(corpus_copy())
    original = empty_box.store.get_document("zenfix-results-fy2025-q4@1")

    base = corpus_copy().parent

    def tamper(manifest: dict[str, Any]) -> None:
        item = entry(manifest, "zenfix-results-fy2025-q4", 1)
        path = base / item["path"]
        changed = path.read_bytes().replace(b"14,430.59", b"19,430.59")
        assert changed != path.read_bytes()
        path.write_bytes(changed)
        item["sha256"] = hashlib.sha256(changed).hexdigest()  # a self-consistent but different delivery

    report = empty_box.ingestion.ingest(corpus_copy(tamper))
    assert outcomes(report)["zenfix-results-fy2025-q4@1"] == ("rejected", "conflict")
    assert empty_box.store.get_document("zenfix-results-fy2025-q4@1") == original
    facts = empty_box.store.facts_for_versions(["zenfix-results-fy2025-q4@1"])
    assert not any(f.reported_text == "19,430.59" for f in facts)


def test_changed_metadata_for_a_stored_revision_is_a_conflict(
    empty_box: Container, corpus_copy: Callable[..., Path]
) -> None:
    empty_box.ingestion.ingest(corpus_copy())

    def backdate(manifest: dict[str, Any]) -> None:
        item = entry(manifest, "zenfix-results-fy2026-q1")
        item["published_at"] = "2025-05-01T10:00:00+05:30"  # would leak a later filing into earlier reports
        item["observed_at"] = "2025-05-01T10:05:00+05:30"

    report = empty_box.ingestion.ingest(corpus_copy(backdate))
    assert outcomes(report)["zenfix-results-fy2026-q1@1"] == ("rejected", "conflict")
    stored = empty_box.store.get_document("zenfix-results-fy2026-q1@1")
    assert stored.published_at.isoformat() == "2025-08-12T10:50:00+00:00"


def test_bytes_that_do_not_match_their_pinned_hash_are_never_parsed(
    empty_box: Container, corpus_copy: Callable[..., Path]
) -> None:
    def keep_one(manifest: dict[str, Any]) -> None:
        only(manifest, "kavdemo-results-fy2025-q4@1")

    manifest_path = corpus_copy(keep_one)
    target = manifest_path.parent / "documents" / "kavdemo-results-fy2025-q4-r1.html"
    assert target.is_file()
    target.write_bytes(target.read_bytes() + b"<!-- altered in transit -->")

    report = empty_box.ingestion.ingest(manifest_path)
    assert outcomes(report) == {"kavdemo-results-fy2025-q4@1": ("inaccessible", "integrity_mismatch")}
    stored = empty_box.store.get_document("kavdemo-results-fy2025-q4@1")
    assert stored.status == "inaccessible"
    assert empty_box.store.facts_for_versions(["kavdemo-results-fy2025-q4@1"]) == []


def test_missing_content_is_flagged_and_recovers_when_it_arrives(
    empty_box: Container, corpus_copy: Callable[..., Path]
) -> None:
    def keep_one(manifest: dict[str, Any]) -> None:
        only(manifest, "kavdemo-results-fy2025-q4@1")

    manifest_path = corpus_copy(keep_one)
    target = manifest_path.parent / "documents" / "kavdemo-results-fy2025-q4-r1.html"
    content = target.read_bytes()
    target.unlink()

    first = empty_box.ingestion.ingest(manifest_path)
    assert outcomes(first) == {"kavdemo-results-fy2025-q4@1": ("inaccessible", "content_missing")}
    request = BriefRequest(issuer="NSE:KAVDEMO", as_of="2025-06-30T18:00:00+05:30", periods=["Q4 FY2024-25"])
    degraded = empty_box.briefs.build(request)
    assert {f.code for f in degraded.flags} >= {"inaccessible_document", "no_documents"}
    assert all(c.value is None for c in degraded.claims)

    again = empty_box.ingestion.ingest(manifest_path)
    assert outcomes(again) == {"kavdemo-results-fy2025-q4@1": ("unchanged", "content_missing")}

    target.write_bytes(content)
    recovered = empty_box.ingestion.ingest(manifest_path)
    assert outcomes(recovered) == {"kavdemo-results-fy2025-q4@1": ("ingested", None)}
    healthy = empty_box.briefs.build(request)
    assert "inaccessible_document" not in {f.code for f in healthy.flags}
    assert any(c.value is not None for c in healthy.claims)


def test_out_of_order_revisions_are_rejected_then_recover_on_rerun(
    empty_box: Container, corpus_copy: Callable[..., Path]
) -> None:
    def reversed_order(manifest: dict[str, Any]) -> None:
        only(manifest, "zenfix-results-fy2025-q4@2", "zenfix-results-fy2025-q4@1")

    manifest_path = corpus_copy(reversed_order)
    first = empty_box.ingestion.ingest(manifest_path)
    assert outcomes(first) == {
        "zenfix-results-fy2025-q4@2": ("rejected", "conflict"),
        "zenfix-results-fy2025-q4@1": ("ingested", None),
    }
    second = empty_box.ingestion.ingest(manifest_path)
    assert outcomes(second) == {
        "zenfix-results-fy2025-q4@2": ("ingested", None),
        "zenfix-results-fy2025-q4@1": ("unchanged", None),
    }


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (
            {"source_id": "nse-corporate-filings", "source_url": "https://www.nseindia.com/corporate/x.html"},
            "permission_denied",
        ),
        ({"source_id": "fixture-bse-filings"}, "source_not_allowlisted"),  # right source id, wrong host
        ({"source_url": "https://nse-filings.example/corporate/../x.html"}, "source_not_allowlisted"),
        ({"issuer_id": "iss-unknown"}, "invalid_input"),
        ({"path": "../../../config/source_registry.v1.json"}, "invalid_input"),
        ({"path": "/etc/hosts"}, "invalid_input"),
    ],
)
def test_one_bad_entry_is_rejected_without_stopping_the_run(
    empty_box: Container, corpus_copy: Callable[..., Path], change: dict, code: str
) -> None:
    def edit(manifest: dict[str, Any]) -> None:
        only(manifest, "zenfix-results-fy2024-q4@1", "kavdemo-results-fy2025-q4@1")
        manifest["documents"][0].update(change)

    report = empty_box.ingestion.ingest(corpus_copy(edit))
    assert outcomes(report) == {
        "zenfix-results-fy2024-q4@1": ("rejected", code),
        "kavdemo-results-fy2025-q4@1": ("ingested", None),
    }
    assert empty_box.store.get_document("zenfix-results-fy2024-q4@1") is None


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (lambda m: m.update(schema_version=2), ErrorCode.UNSUPPORTED_SCHEMA_VERSION),
        (lambda m: m.pop("schema_version"), ErrorCode.UNSUPPORTED_SCHEMA_VERSION),
        (lambda m: m.update(synthetic=False), ErrorCode.PERMISSION_DENIED),
        (lambda m: m.update(documents=[]), ErrorCode.INVALID_INPUT),
        (lambda m: m["documents"][0].update(published_at="2025-05-21 17:40"), ErrorCode.INVALID_INPUT),
        (lambda m: m["documents"][0].update(api_key="x"), ErrorCode.INVALID_INPUT),
    ],
)
def test_an_invalid_manifest_is_refused_before_anything_is_written(
    empty_box: Container, corpus_copy: Callable[..., Path], edit: Callable, code: ErrorCode
) -> None:
    with pytest.raises(ResearchError) as caught:
        empty_box.ingestion.ingest(corpus_copy(edit))
    assert caught.value.code is code
    assert row_counts(empty_box) == {"documents": {}, "facts": 0, "chunks": 0}
    assert empty_box.store.list_runs() == []


_TAMPER = {
    "raw": (
        "SELECT raw FROM documents WHERE version_id = ?",
        "UPDATE documents SET raw = ? WHERE version_id = ?",
    ),
    "canonical_text": (
        "SELECT canonical_text FROM documents WHERE version_id = ?",
        "UPDATE documents SET canonical_text = ? WHERE version_id = ?",
    ),
    "fact": ("SELECT body FROM facts WHERE fact_id = ?", "UPDATE facts SET body = ? WHERE fact_id = ?"),
}


def _corrupt(box: Container, what: str, key: str, change: Callable[[Any], Any]) -> None:
    """Rewrite one stored value behind the service's back, as disk corruption or tampering would."""
    select, update = _TAMPER[what]
    connection = sqlite3.connect(str(box.settings.db_path))
    with connection:
        (value,) = connection.execute(select, (key,)).fetchone()
        changed = change(value)
        assert changed != value
        assert connection.execute(update, (changed, key)).rowcount == 1
    connection.close()


def test_tampered_source_bytes_fail_closed(empty_box: Container) -> None:
    empty_box.ingestion.ingest(empty_box.settings.manifest)
    assert empty_box.briefs.build(ZENFIX_REQUEST).claims
    _corrupt(
        empty_box, "raw", "zenfix-results-fy2025-q4@2", lambda raw: raw.replace(b"14,017.99", b"94,017.99")
    )
    with pytest.raises(ResearchError) as caught:
        empty_box.briefs.build(ZENFIX_REQUEST)
    assert caught.value.code is ErrorCode.INTEGRITY_ERROR


def test_tampered_canonical_text_fails_closed(empty_box: Container) -> None:
    empty_box.ingestion.ingest(empty_box.settings.manifest)
    _corrupt(
        empty_box,
        "canonical_text",
        "zenfix-results-fy2025-q4@2",
        lambda text: text.replace("14,017.99", "94,017.99"),
    )
    with pytest.raises(ResearchError) as caught:
        empty_box.briefs.build(ZENFIX_REQUEST)
    assert caught.value.code is ErrorCode.INTEGRITY_ERROR


def test_a_stored_fact_that_no_longer_matches_its_quote_fails_closed(empty_box: Container) -> None:
    empty_box.ingestion.ingest(empty_box.settings.manifest)
    fact = next(
        f
        for f in empty_box.store.facts_for_versions(["zenfix-results-fy2025-q4@2"])
        if (f.metric, f.period.key, f.basis) == ("net_profit", "quarter:2025-03-31", "consolidated")
    )
    assert fact.value is not None

    def inflate(body: str) -> str:
        data = json.loads(body)
        data["value"] = "9401799000"
        return json.dumps(data)

    _corrupt(empty_box, "fact", fact.fact_id, inflate)
    with pytest.raises(ResearchError) as caught:
        empty_box.briefs.build(ZENFIX_REQUEST)
    assert caught.value.code is ErrorCode.INTEGRITY_ERROR
    assert "not supported by its cited evidence" in caught.value.message


def test_a_store_that_was_never_initialised_is_reported_as_unavailable(tmp_path: Path) -> None:
    from ..conftest import settings_for

    box = build_container(settings_for(tmp_path / "absent" / "research.sqlite"))
    with pytest.raises(ResearchError) as caught:
        box.briefs.build(ZENFIX_REQUEST)
    assert caught.value.code is ErrorCode.STORAGE_UNAVAILABLE
    assert not (tmp_path / "absent").exists(), "a read must not create a store"


def test_a_store_from_a_newer_build_is_refused(tmp_path: Path) -> None:
    from ..conftest import settings_for

    path = tmp_path / "research.sqlite"
    connection = sqlite3.connect(str(path))
    connection.execute("PRAGMA user_version = 99")
    connection.close()
    with pytest.raises(ResearchError) as caught:
        build_container(settings_for(path)).store.initialize()
    assert caught.value.code is ErrorCode.UNSUPPORTED_SCHEMA_VERSION


def test_ingestion_report_is_machine_readable(empty_box: Container) -> None:
    report = empty_box.ingestion.ingest(empty_box.settings.manifest)
    data = json.loads(report.model_dump_json())
    assert data["schema_version"] == 1
    assert data["manifest_hash"].startswith("sha256:")
    assert {o["outcome"] for o in data["outcomes"]} == {"ingested", "inaccessible", "rejected"}
