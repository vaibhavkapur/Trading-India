"""Golden extraction, citation and retrieval evaluation, and reproducibility of generated artefacts."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from research_agent.cli import main
from research_agent.config import PROJECT_ROOT, load_settings
from research_agent.services.evaluation import run_evaluation


@pytest.fixture(scope="module")
def evaluation(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return run_evaluation(load_settings({}), tmp_path_factory.mktemp("evaluation"))


def test_extraction_matches_the_golden_corpus_exactly(evaluation: dict[str, Any]) -> None:
    extraction = evaluation["extraction"]
    assert extraction["golden_facts"] == 545
    assert extraction["exact_matches"] == extraction["extracted_facts"] == extraction["golden_facts"]
    assert extraction["precision"] == extraction["recall"] == 1.0
    assert extraction["mismatches"] == extraction["unexpected_facts"] == []


def test_every_citation_verifies_against_its_source_hash(evaluation: dict[str, Any]) -> None:
    citations = evaluation["citations"]
    assert citations["facts"] == 545
    assert citations["evidence_verified_against_source_hash"] == citations["facts"]
    assert citations["quote_contains_reported_figure"] == citations["facts"]
    assert citations["failures"] == []


def test_document_outcomes_match_the_golden_corpus(evaluation: dict[str, Any]) -> None:
    assert evaluation["documents"]["mismatches"] == []
    assert evaluation["documents"]["outcomes"] == {"ingested": 9, "inaccessible": 1, "rejected": 1}
    assert evaluation["rerun_is_idempotent"]["passed"] is True


def test_retrieval_does_not_regress(evaluation: dict[str, Any]) -> None:
    """Thresholds are the values measured on this corpus on 2026-11-28 (nine queries). They guard
    against regressions; they are not a claim about retrieval quality on real filings."""
    for channel in ("lexical", "vector", "hybrid"):
        result = evaluation["retrieval"][channel]
        assert result["queries"] == 9
        assert result["recall_at_3"] == 1.0, channel
        assert result["recall_at_5"] == 1.0, channel
    assert evaluation["retrieval"]["hybrid"]["mrr"] >= 0.83
    assert evaluation["retrieval"]["lexical"]["mrr"] >= 0.88


def test_golden_brief_scenarios_and_required_scenarios_pass(evaluation: dict[str, Any]) -> None:
    assert [b["name"] for b in evaluation["briefs"]] == [
        "zenfix_before_restatement",
        "zenfix_after_restatement",
        "kavdemo_inaccessible_filing",
        "nilsamp_undeclared_unit_and_basis",
    ]
    assert all(b["passed"] and not b["failures"] for b in evaluation["briefs"])
    assert all(s["passed"] for s in evaluation["required_scenarios"].values())
    assert len(evaluation["required_scenarios"]) == 5
    assert evaluation["passed"] is True


def test_performance_evidence_states_its_workload_and_environment(evaluation: dict[str, Any]) -> None:
    performance = evaluation["performance"]
    assert performance["workload"] == {"seed": 20261128, "documents": 10, "facts": 545, "chunks": 193}
    assert {"python", "platform", "sqlite", "embedder"} <= set(performance["environment"])
    assert performance["search_hybrid"]["runs"] == performance["build_brief"]["runs"] == 15
    # Generous ceilings that catch an accidental quadratic blow-up without being timing-sensitive.
    assert performance["ingest_corpus_ms"] < 10_000
    assert performance["build_brief"]["median_ms"] < 2_000


def test_fixtures_are_reproducible_from_their_seed() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(PROJECT_ROOT / "scripts" / "generate_fixtures.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_fixture_generator_does_not_import_the_package_it_grades() -> None:
    import ast

    tree = ast.parse((PROJECT_ROOT / "scripts" / "generate_fixtures.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert "research_agent" not in imported


def test_committed_examples_are_exactly_what_the_demo_produces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.delenv("TRADING_MODE", raising=False)
    monkeypatch.setenv("FRA_DB_PATH", str(tmp_path / "unused.sqlite"))
    assert main(["demo", "--out", str(tmp_path / "examples")]) == 0
    capsys.readouterr()
    produced = {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / "examples").iterdir()}
    committed = {
        p.name: p.read_text(encoding="utf-8") for p in (PROJECT_ROOT / "examples").iterdir() if p.is_file()
    }
    assert sorted(produced) == sorted(committed)
    assert produced == committed
    for name, text in committed.items():
        if name.endswith(".brief.json"):
            assert json.loads(text)["mode"] == "fixture"
