"""Integration tests for FastAPI endpoints, SQLite restart/rerun idempotency, error propagation, and redaction."""

from __future__ import annotations

import io
import logging
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tax_cost_engine.adapters.config import EngineConfig
from tax_cost_engine.adapters.fixture_provider import FixtureProvider
from tax_cost_engine.domain.errors import ErrorCode, SourceUnavailableError
from tax_cost_engine.domain.models import ExecutionMode, LotMethod
from tax_cost_engine.services.api import create_app
from tax_cost_engine.services.engine import TaxCostEngineService
from tax_cost_engine.services.observability import RedactedJsonLogger

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = PROJECT_ROOT / "fixtures"


def _make_config(tmp_path: Path, fixture_root: Path = FIXTURES) -> EngineConfig:
    return EngineConfig(
        mode=ExecutionMode.FIXTURE,
        fixture_root=fixture_root,
        db_path=tmp_path / "ledger.sqlite3",
        instrument_master_manifest=None,
        api_host="127.0.0.1",
        api_port=8030,
        source_max_age_days=180,
        log_level="WARNING",
    )


def test_sqlite_restart_and_rerun_idempotency(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    svc1 = TaxCostEngineService(cfg, persist=True, as_of_ist=date(2026, 11, 28))
    trades, _ = svc1.fixtures.load_trades("trades_fy2025_26.v1.json")
    notes, _ = svc1.fixtures.load_contract_notes("contract_notes_synthetic.v1.json")

    rep1 = svc1.generate_fy_report(
        financial_year="FY2025-26", trades=trades, contract_notes=notes, lot_method=LotMethod.FIFO
    )
    assert svc1.store is not None
    counts_after_first = svc1.store.counts()

    # Simulate process restart + rerun on the exact same DB
    svc2 = TaxCostEngineService(cfg, persist=True, as_of_ist=date(2026, 11, 28))
    rep2 = svc2.generate_fy_report(
        financial_year="FY2025-26", trades=trades, contract_notes=notes, lot_method=LotMethod.FIFO
    )
    assert svc2.store is not None
    counts_after_rerun = svc2.store.counts()

    assert counts_after_first == counts_after_rerun
    assert rep1.report_id == rep2.report_id
    assert rep1.charges_summary == rep2.charges_summary
    assert rep1.tax_reporting_inputs == rep2.tax_reporting_inputs

    loaded = svc2.store.get_fy_report(rep1.report_id)
    assert loaded is not None
    assert loaded.report_id == rep1.report_id

    # Verify local data deletion procedure
    svc2.store.purge_all()
    assert all(v == 0 for v in svc2.store.counts().values())


def test_fastapi_end_to_end_and_error_propagation(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    svc = TaxCostEngineService(cfg, persist=True, as_of_ist=date(2026, 11, 28))
    client = TestClient(create_app(svc))

    health = client.get("/health", headers={"X-Correlation-ID": "cid-int-test-01"})
    assert health.status_code == 200
    assert health.headers["X-Correlation-ID"] == "cid-int-test-01"
    assert health.json()["status"] == "ok"

    caps = client.get("/v1/capabilities")
    assert caps.status_code == 200
    assert len(caps.json()["brokers"]) == 4

    sources = client.get("/v1/sources")
    assert sources.status_code == 200
    assert sources.json()["meta"]["entry_count"] >= 10

    trades, _ = svc.fixtures.load_trades("trades_fy2025_26.v1.json")
    notes, _ = svc.fixtures.load_contract_notes("contract_notes_synthetic.v1.json")

    fy_resp = client.post(
        "/v1/reports/fy",
        json={
            "financial_year": "FY2025-26",
            "trades": [t.model_dump(mode="json") for t in trades],
            "contract_notes": [n.model_dump(mode="json") for n in notes],
            "lot_method": "FIFO",
        },
    )
    assert fy_resp.status_code == 200
    fy_json = fy_resp.json()
    assert fy_json["financial_year"] == "FY2025-26"
    assert fy_json["reconciliation_summary"]["discrepancy_count"] == 1
    assert fy_json["reconciliation_summary"]["matched_count"] == 2

    # Missing schedule propagates structured SCHEDULE_NOT_FOUND (HTTP 404)
    bad_trade = trades[0].model_copy(update={"broker": "upstox"}).model_dump(mode="json")
    err_resp = client.post("/v1/charges/calculate", json={"trades": [bad_trade]})
    assert err_resp.status_code == 404
    assert err_resp.json()["error_code"] == "SCHEDULE_NOT_FOUND"

    # Metrics recorded both success and failure categories
    metrics = client.get("/v1/metrics").json()["metrics"]
    assert metrics["requests_success"]["generate_fy_report"] >= 1
    assert metrics["failures_by_error_code"]["SCHEDULE_NOT_FOUND"] >= 1


def test_unavailable_fixture_directory_raises_source_unavailable(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_fixtures"
    empty_dir.mkdir()
    provider = FixtureProvider(empty_dir)
    with pytest.raises(SourceUnavailableError) as exc_info:
        provider.load_source_register()
    assert exc_info.value.code == ErrorCode.SOURCE_UNAVAILABLE


def test_structured_logger_redacts_account_and_pan() -> None:
    stream = io.StringIO()
    logger_obj = RedactedJsonLogger(name="ttce_redact_test", level="INFO")
    logger_obj._logger.handlers.clear()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger_obj._logger.addHandler(handler)

    synthetic_pan = "ABCDE" + "9876" + "Z"
    logger_obj.emit(
        "INFO",
        "test_event",
        account_ref="SECRET_ACCT_99",
        note=f"PAN {synthetic_pan} email user@example.com",
    )
    output = stream.getvalue()
    assert "SECRET_ACCT_99" not in output
    assert synthetic_pan not in output
    assert "user@example.com" not in output
    assert "[REDACTED]" in output
    assert "[REDACTED_PAN]" in output
