"""Versioned contracts: schema snapshots, fixture files, the instrument-master consumer contract
and behaviour on unsupported schema versions."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from research_agent.adapters.instrument_master import CONTRACT_NAME, FixtureInstrumentMaster
from research_agent.config import PROJECT_ROOT
from research_agent.domain.errors import ErrorCode, ResearchError
from research_agent.domain.models import (
    Document,
    FinancialFact,
    Manifest,
    ResearchBrief,
    ResearchClaim,
    SourceRegistry,
)
from research_agent.services.catalog import MetricCatalog
from research_agent.services.loading import check_schema_version, read_json


def test_contract_snapshots_match_the_models() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(PROJECT_ROOT / "scripts" / "export_contracts.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_the_plan_contract_fields_are_present() -> None:
    """plan.md: Document(source_url, published_at, period_end, hash), FinancialFact(unit, basis, period),
    ResearchClaim(evidence_ids)."""
    assert {"source_url", "published_at", "period_end", "hash"} <= set(Document.model_fields)
    assert {"unit", "basis", "period"} <= set(FinancialFact.model_fields)
    assert "evidence_ids" in ResearchClaim.model_fields
    for model in (Document, FinancialFact, ResearchClaim, ResearchBrief):
        assert "schema_version" in model.model_fields


def test_fixture_files_validate_against_their_contracts() -> None:
    manifest = Manifest.model_validate(
        read_json(PROJECT_ROOT / "fixtures/filings/manifest.v1.json", "manifest")[0]
    )
    assert manifest.synthetic is True
    registry = SourceRegistry.model_validate(
        read_json(PROJECT_ROOT / "config/source_registry.v1.json", "registry")[0]
    )
    assert {s.source_id for s in registry.sources} >= {e.source_id for e in manifest.documents} - {
        "unofficial-mirror"
    }
    assert MetricCatalog.load(PROJECT_ROOT / "config/metric_catalog.v1.json").version


def test_contracts_reject_unknown_fields() -> None:
    data = read_json(PROJECT_ROOT / "fixtures/filings/manifest.v1.json", "manifest")[0]
    data["documents"][0]["broker_account"] = "x"
    with pytest.raises(ValueError):
        Manifest.model_validate(data)


@pytest.mark.parametrize("version", [0, 2, "1", None, 1.0, True])
def test_unsupported_schema_versions_are_refused(version: object) -> None:
    with pytest.raises(ResearchError) as caught:
        check_schema_version({"schema_version": version}, "manifest")
    assert caught.value.code is ErrorCode.UNSUPPORTED_SCHEMA_VERSION


def test_a_missing_schema_version_is_refused() -> None:
    with pytest.raises(ResearchError) as caught:
        check_schema_version({}, "manifest")
    assert caught.value.code is ErrorCode.UNSUPPORTED_SCHEMA_VERSION


@pytest.mark.parametrize(
    "content", ["", "{", "[]", '"text"', "null", '{"schema_version": 1, "schema_version": 2}']
)
def test_malformed_files_are_invalid_input_or_unsupported(tmp_path: Path, content: str) -> None:
    path = tmp_path / "file.json"
    path.write_text(content)
    with pytest.raises(ResearchError) as caught:
        data, _ = read_json(path, "manifest")
        check_schema_version(data, "manifest")
    assert caught.value.code in (ErrorCode.INVALID_INPUT, ErrorCode.UNSUPPORTED_SCHEMA_VERSION)


def test_a_missing_file_is_reported_as_unavailable(tmp_path: Path) -> None:
    with pytest.raises(ResearchError) as caught:
        read_json(tmp_path / "absent.json", "manifest")
    assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE
    assert str(tmp_path) not in caught.value.message, "error messages do not leak directory paths"


# --- consumer contract with the instrument master (project 26) ---------------------------------

INSTRUMENTS = PROJECT_ROOT / "fixtures" / "instrument_master" / "instruments.v1.json"


def test_instrument_master_fixture_declares_the_pinned_contract() -> None:
    data = json.loads(INSTRUMENTS.read_text(encoding="utf-8"))
    assert data["contract"] == CONTRACT_NAME == "instrument-master.cash-equity.v1"
    assert data["synthetic"] is True
    for instrument in data["instruments"]:
        assert instrument["exchange"] in ("NSE", "BSE")
        assert instrument["isin"].startswith("ZZ")


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("contract", "instrument-master.cash-equity.v2", ErrorCode.UNSUPPORTED_SCHEMA_VERSION),
        ("contract", "instrument-master.derivatives.v1", ErrorCode.UNSUPPORTED_SCHEMA_VERSION),
        ("schema_version", 2, ErrorCode.UNSUPPORTED_SCHEMA_VERSION),
        ("synthetic", False, ErrorCode.PERMISSION_DENIED),
    ],
)
def test_instrument_master_refuses_other_contracts(
    tmp_path: Path, field: str, value: object, code: ErrorCode
) -> None:
    data = json.loads(INSTRUMENTS.read_text(encoding="utf-8"))
    data[field] = value
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ResearchError) as caught:
        FixtureInstrumentMaster.load(path)
    assert caught.value.code is code


def test_instrument_master_refuses_derivative_segments(tmp_path: Path) -> None:
    data = json.loads(INSTRUMENTS.read_text(encoding="utf-8"))
    data["instruments"][0]["exchange"] = "NFO"
    path = tmp_path / "instruments.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ResearchError) as caught:
        FixtureInstrumentMaster.load(path)
    assert caught.value.code is ErrorCode.INVALID_INPUT
