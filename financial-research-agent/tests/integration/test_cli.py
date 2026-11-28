"""The command line, run in-process with an isolated store."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_agent.cli import main

AS_OF = "2025-06-30T18:00:00+05:30"


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    for name in ("TRADING_MODE", "FRA_MANIFEST", "FRA_HOST", "FRA_PORT", "FRA_LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FRA_DB_PATH", str(tmp_path / "research.sqlite"))

    def run(*args: str) -> tuple[int, str, str]:
        code = main(list(args))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def test_ingest_then_query(cli) -> None:
    code, out, _ = cli("ingest")
    assert code == 0
    assert json.loads(out)["counts"] == {"ingested": 9, "unchanged": 0, "inaccessible": 1, "rejected": 1}

    code, out, _ = cli("resolve", "NSE:ZENFIX", "--on", "2025-06-30")
    assert (code, json.loads(out)["issuer_id"]) == (0, "iss-zenfix")

    code, out, _ = cli("documents", "--issuer", "NSE:ZENFIX", "--as-of", "2025-05-31T18:00:00+05:30")
    versions = {d["version_id"] for d in json.loads(out)}
    assert code == 0
    assert "zenfix-results-fy2025-q4@1" in versions
    assert "zenfix-results-fy2025-q4@2" not in versions

    code, out, _ = cli(
        "search", "why was tax expense understated", "--issuer", "NSE:ZENFIX", "--as-of", AS_OF, "-k", "3"
    )
    hits = json.loads(out)["hits"]
    assert code == 0
    assert hits[0]["evidence"]["version_id"] == "zenfix-results-fy2025-q4@2"

    code, out, _ = cli("health")
    assert json.loads(out)["counters"]["ingest_runs"] == 1


def test_brief_as_markdown_json_and_file(cli, tmp_path: Path) -> None:
    cli("ingest")
    args = (
        "brief",
        "--issuer",
        "NSE:ZENFIX",
        "--as-of",
        AS_OF,
        "--period",
        "Q4 FY2024-25",
        "--period",
        "FY2024-25",
    )
    code, markdown, _ = cli(*args)
    assert code == 0
    assert markdown.startswith("# Research brief: Zentara Fixture Industries Limited")
    assert "`restatement`" in markdown

    code, out, _ = cli(*args, "--format", "json")
    brief = json.loads(out)
    assert brief["request"]["as_of"] == "2025-06-30T12:30:00Z"

    target = tmp_path / "out" / "brief.md"
    code, out, _ = cli(*args, "--out", str(target))
    assert code == 0
    assert target.read_text(encoding="utf-8") == markdown
    assert brief["brief_id"] in out

    evidence_id = next(iter(brief["evidence"]))
    code, out, _ = cli("evidence", evidence_id)
    assert (code, json.loads(out)["evidence_id"]) == (0, evidence_id)


def test_strict_ingest_exits_non_zero_when_a_document_is_rejected(cli) -> None:
    code, _, _ = cli("ingest", "--strict")
    assert code == 3


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (("brief", "--issuer", "NSE:NOPE", "--as-of", AS_OF, "--period", "FY25"), "not_found"),
        (("brief", "--issuer", "NILSAMP", "--as-of", AS_OF, "--period", "FY25"), "ambiguous_instrument"),
        (("brief", "--issuer", "NSE:ZENFIX", "--as-of", "2025-06-30", "--period", "FY25"), "invalid_input"),
        (("brief", "--issuer", "NSE:ZENFIX", "--as-of", AS_OF, "--period", "soon"), "invalid_input"),
        (("resolve", "NSE:ZENFIX", "--on", "30/06/2025"), "invalid_input"),
        (("evidence", "ev_missing"), "not_found"),
        (("ingest", "--manifest", "does-not-exist.json"), "source_unavailable"),
    ],
)
def test_errors_are_json_on_stderr_with_exit_code_2(cli, args: tuple, code: str) -> None:
    cli("ingest")
    status, out, err = cli(*args)
    assert status == 2
    assert out == ""
    assert json.loads(err.strip().splitlines()[-1])["error"]["code"] == code


def test_querying_before_ingesting_explains_what_to_do(cli) -> None:
    status, _, err = cli("brief", "--issuer", "NSE:ZENFIX", "--as-of", AS_OF, "--period", "FY25")
    assert status == 2
    body = json.loads(err.strip().splitlines()[-1])["error"]
    assert body["code"] == "storage_unavailable"
    assert "ingest" in body["message"]


@pytest.mark.parametrize(
    ("env", "code"),
    [
        ({"TRADING_MODE": "live_read_only"}, "unsupported_capability"),
        ({"TRADING_MODE": "paper"}, "unsupported_capability"),
        ({"TRADING_MODE": "production"}, "invalid_input"),
        ({"FRA_HOST": "0.0.0.0"}, "permission_denied"),  # noqa: S104
    ],
)
def test_unsupported_configuration_stops_every_command(
    cli, monkeypatch: pytest.MonkeyPatch, env: dict, code: str
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    for command in (("ingest",), ("health",), ("demo",)):
        status, out, err = cli(*command)
        assert status == 2
        assert out == ""
        assert json.loads(err.strip().splitlines()[-1])["error"]["code"] == code


def test_reset_removes_the_store(cli, tmp_path: Path) -> None:
    cli("ingest")
    assert (tmp_path / "research.sqlite").is_file()
    code, _, _ = cli("reset")
    assert code == 0
    assert not (tmp_path / "research.sqlite").exists()


def test_evaluate_demo_and_report_write_machine_readable_output(cli, tmp_path: Path) -> None:
    code, out, _ = cli("evaluate", "--out", str(tmp_path / "evaluation.json"))
    assert code == 0
    assert json.loads((tmp_path / "evaluation.json").read_text(encoding="utf-8"))["passed"] is True

    code, out, _ = cli("demo", "--out", str(tmp_path / "examples"))
    assert code == 0
    assert "idempotent" in out
    assert len(list((tmp_path / "examples").glob("*.brief.md"))) == 4
    assert not (tmp_path / "research.sqlite").exists(), "the demo uses a throwaway store"

    code, out, _ = cli("report", "--out", str(tmp_path / "reports"))
    assert code == 0
    report = json.loads((tmp_path / "reports" / "validation_report.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["assumptions"] and report["not_verified"] and report["known_issues"]
    assert set(report["evaluation"]["required_scenarios"]) == {
        "every_numeric_claim_cites_evidence",
        "lakh_crore_conversion_exact",
        "no_future_filing_in_historical_report",
        "restatement_preserves_prior_version",
        "inaccessible_document_flagged_not_hallucinated",
    }
    assert (
        (tmp_path / "reports" / "validation_report.md")
        .read_text(encoding="utf-8")
        .startswith("# Validation report")
    )
