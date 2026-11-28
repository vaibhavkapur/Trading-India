"""Dependency failure, timeout-equivalent and bad-input handling at the provider.

The fixture provider has no network, so "dependency failure" means a source
document that is absent, unreadable, unexpected or oversized. One account's
failure degrades the report; shared reference data failing stops the run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cross_broker_risk.adapters.fixture_provider import FixtureInputProvider
from cross_broker_risk.errors import ErrorCode, RiskEngineError
from tests.conftest import provider_for

DHAN = "brokers/dhan_dh-main.v1.json"


def edit(root: Path, relative: str, mutate) -> None:
    path = root / relative
    document = json.loads(path.read_text("utf-8"))
    mutate(document)
    path.write_text(json.dumps(document), "utf-8")


def run(root: Path, settings, scenario: str = "baseline") -> dict[str, Any]:
    engine, provider = provider_for(root, settings)
    return engine.run(provider.load(scenario))


def dhan_account(report: dict[str, Any]) -> dict[str, Any]:
    return next(a for a in report["accounts"] if a["broker"] == "dhan")


def assert_partial_without_dhan(report: dict[str, Any], reason: str) -> None:
    account = dhan_account(report)
    assert account["status"] == "MISSING"
    assert account["reasons"] == [reason]
    assert account["position_count"] == 0 and account["snapshot_as_of"] is None
    completeness = report["completeness"]
    assert completeness["status"] == "PARTIAL"
    assert completeness["missing_accounts"] == 1 and completeness["complete_accounts"] == 2
    assert {"code": reason, "scope": "account:dhan:dh-main"} in completeness["reasons"]
    assert all(not p["position_id"].startswith("dhan:") for p in report["positions"])
    assert any(
        w["code"] == reason and w["scope"] == "account:dhan:dh-main" for w in report["warnings"]
    )


# ---- one account failing degrades the aggregate ---------------------------


def test_missing_snapshot_file(fixture_copy, settings):
    (fixture_copy / DHAN).unlink()
    assert_partial_without_dhan(run(fixture_copy, settings), "SOURCE_UNAVAILABLE")


def test_snapshot_reporting_itself_unavailable(degraded_report):
    assert_partial_without_dhan(degraded_report, "SOURCE_UNAVAILABLE")


def test_corrupt_snapshot_body(fixture_copy, settings):
    (fixture_copy / DHAN).write_text('{"schema_version": "cbpr.broker_snap', "utf-8")
    assert_partial_without_dhan(run(fixture_copy, settings), "INVALID_INPUT")


def test_snapshot_with_an_unsupported_schema_version(fixture_copy, settings):
    edit(fixture_copy, DHAN, lambda d: d.update(schema_version="cbpr.broker_snapshot.v2"))
    assert_partial_without_dhan(run(fixture_copy, settings), "UNSUPPORTED_SCHEMA_VERSION")


def test_snapshot_denied_by_the_broker(fixture_copy, settings):
    def deny(d):
        d.update(
            status="UNAVAILABLE",
            error_code="PERMISSION_DENIED",
            scope=[],
            holdings=[],
            positions=[],
        )

    edit(fixture_copy, DHAN, deny)
    assert_partial_without_dhan(run(fixture_copy, settings), "PERMISSION_DENIED")


def test_snapshot_belonging_to_another_account(fixture_copy, settings):
    edit(fixture_copy, DHAN, lambda d: d.update(account_alias="dh-other"))
    assert_partial_without_dhan(run(fixture_copy, settings), "INVALID_INPUT")


def test_snapshot_path_escaping_the_fixture_root(fixture_copy, settings):
    outside = fixture_copy.parent / "outside.json"
    outside.write_text((fixture_copy / DHAN).read_text("utf-8"), "utf-8")

    def point_outside(d):
        d["accounts"][2]["snapshot"] = "../outside.json"

    edit(fixture_copy, "scenarios/baseline/manifest.json", point_outside)
    assert_partial_without_dhan(run(fixture_copy, settings), "INVALID_INPUT")


def test_snapshot_with_too_many_lines(fixture_copy, settings):
    provider = FixtureInputProvider(fixture_copy, 5_000_000, max_positions_per_snapshot=2)
    inputs = provider.load("baseline")
    failed = [a for a in inputs.accounts if a.failure is not None]
    assert failed and all(a.failure.code is ErrorCode.INVALID_INPUT for a in failed)


def test_snapshot_observed_after_the_valuation_time_is_not_used(fixture_copy, settings):
    edit(
        fixture_copy,
        DHAN,
        lambda d: d.update(as_of="2026-11-27T09:31:00Z", ingested_at="2026-11-27T09:31:02Z"),
    )
    assert_partial_without_dhan(run(fixture_copy, settings), "INVALID_INPUT")


def test_stale_snapshot_is_used_but_flagged(fixture_copy, settings):
    edit(fixture_copy, DHAN, lambda d: d.update(as_of="2026-11-27T09:00:00Z"))
    report = run(fixture_copy, settings)
    account = dhan_account(report)
    assert account["status"] == "COMPLETE" and account["snapshot_stale"] is True
    assert account["snapshot_age_seconds"] == 1800
    assert account["reasons"] == ["SNAPSHOT_STALE"]
    assert account["position_count"] == 3  # still in the aggregate
    assert report["freshness"]["stale_snapshots"] == 1
    warning = next(w for w in report["warnings"] if w["code"] == "SNAPSHOT_STALE")
    assert warning["scope"] == "account:dhan:dh-main"
    # Staleness is a freshness problem, not a coverage problem: nothing is missing.
    assert warning["affects_completeness"] is False
    assert report["completeness"]["status"] == "COMPLETE"


def test_snapshot_covering_only_holdings_is_partial(fixture_copy, settings):
    edit(fixture_copy, DHAN, lambda d: d.update(scope=["holdings"], positions=[]))
    report = run(fixture_copy, settings)
    account = dhan_account(report)
    assert account["status"] == "PARTIAL"
    assert account["sections_included"] == ["holdings"]
    assert account["reasons"] == ["ACCOUNT_PARTIAL"]
    assert report["completeness"]["status"] == "PARTIAL"
    assert report["completeness"]["partial_accounts"] == 1
    assert any(w["code"] == "ACCOUNT_PARTIAL" for w in report["warnings"])


# ---- shared reference data failing stops the run --------------------------


@pytest.mark.parametrize(
    "relative",
    [
        "reference/instruments.v1.json",
        "market/quotes_baseline.v1.json",
        "reference/sectors.v1.json",
        "market/closes_daily.csv",
    ],
)
def test_missing_reference_data_is_fatal(relative, fixture_copy, settings):
    (fixture_copy / relative).unlink()
    _, provider = provider_for(fixture_copy, settings)
    with pytest.raises(RiskEngineError) as caught:
        provider.load("baseline")
    assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE


def test_invalid_instrument_master_is_fatal(fixture_copy, settings):
    edit(
        fixture_copy,
        "reference/instruments.v1.json",
        lambda d: d["instruments"][0].update(lot_size=0),
    )
    _, provider = provider_for(fixture_copy, settings)
    with pytest.raises(RiskEngineError) as caught:
        provider.load("baseline")
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_oversized_reference_file_is_refused(fixture_copy):
    provider = FixtureInputProvider(
        fixture_copy, max_input_file_bytes=200, max_positions_per_snapshot=5000
    )
    with pytest.raises(RiskEngineError) as caught:
        provider.load("baseline")
    assert caught.value.code is ErrorCode.INVALID_INPUT
    assert "input limit" in caught.value.message


@pytest.mark.parametrize(
    "content",
    [
        "date,economic_key,close\n2026-11-26,EQ:X,abc\n",
        "date,economic_key,close\n2026-11-26,EQ:X,-5\n",
        "date,economic_key,close\n2026-11-26,EQ:X,10\n2026-11-26,EQ:X,11\n",
        "day,key,px\n2026-11-26,EQ:X,10\n",
        "",
    ],
)
def test_malformed_price_history_is_fatal(content, fixture_copy, settings):
    (fixture_copy / "market" / "closes_daily.csv").write_text(content, "utf-8")
    _, provider = provider_for(fixture_copy, settings)
    with pytest.raises(RiskEngineError) as caught:
        provider.load("baseline")
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_manifest_in_the_wrong_folder_is_refused(fixture_copy, settings):
    edit(fixture_copy, "scenarios/baseline/manifest.json", lambda d: d.update(scenario_id="other"))
    _, provider = provider_for(fixture_copy, settings)
    with pytest.raises(RiskEngineError) as caught:
        provider.load("baseline")
    assert caught.value.code is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize("scenario_id", ["../baseline", "Baseline", "a", "a/b", "", "x" * 60])
def test_malformed_scenario_ids_never_reach_the_filesystem(scenario_id, provider):
    with pytest.raises(RiskEngineError) as caught:
        provider.load(scenario_id)
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_unknown_scenario_is_source_unavailable(provider):
    with pytest.raises(RiskEngineError) as caught:
        provider.load("no-such-scenario")
    assert caught.value.code is ErrorCode.SOURCE_UNAVAILABLE


def test_empty_fixture_root_lists_no_scenarios(tmp_path):
    assert FixtureInputProvider(tmp_path, 1000, 10).list_scenarios() == []


# ---- data quality problems inside otherwise valid inputs -------------------


def test_quote_missing_for_a_held_instrument_excludes_only_that_position(fixture_copy, settings):
    def drop(d):
        d["quotes"] = [q for q in d["quotes"] if q["instrument_id"] != "NSE:EQ:SYNTECH"]

    edit(fixture_copy, "market/quotes_baseline.v1.json", drop)
    report = run(fixture_copy, settings)

    tech = [p for p in report["positions"] if p["instrument_id"] == "NSE:EQ:SYNTECH"]
    assert len(tech) == 1
    assert tech[0]["valued"] is False and tech[0]["price"]["status"] == "MISSING"
    assert tech[0]["exclusion_reasons"] == ["PRICE_MISSING"]
    assert tech[0]["notional"] is None and tech[0]["delta_exposure"] is None
    assert report["exposure"]["unvalued_positions"] == 1
    assert report["exposure"]["valued_positions"] == 11
    # 11615150.00 less the 256000.00 that could not be valued; not silently zero.
    assert report["exposure"]["gross_notional"] == "11359150.00"
    assert report["completeness"]["status"] == "PARTIAL"
    assert any(w["code"] == "PRICE_MISSING" for w in report["warnings"])
    assert all(not s["complete"] for s in report["stress"]["results"])
    assert "OK" not in {check["status"] for check in report["limits"]["checks"]}


def test_position_in_an_instrument_missing_from_the_master_is_rejected(fixture_copy, settings):
    def add_unknown(d):
        d["holdings"].append(
            {"instrument_id": "NSE:EQ:NOTLISTED", "free_quantity": 10, "pledged_quantity": 0}
        )

    edit(fixture_copy, DHAN, add_unknown)
    report = run(fixture_copy, settings)
    rejected = report["rejected_positions"]
    assert [r["code"] for r in rejected] == ["UNKNOWN_INSTRUMENT"]
    assert dhan_account(report)["rejected_count"] == 1
    assert report["completeness"]["status"] == "PARTIAL"
    assert report["completeness"]["rejected_positions"] == 1
    # The account's valid lines are still aggregated.
    assert report["exposure"]["gross_notional"] == "11615150.00"


def test_price_history_too_short_disables_historical_metrics_only(fixture_copy, settings):
    path = fixture_copy / "market" / "closes_daily.csv"
    lines = path.read_text("utf-8").splitlines()
    path.write_text("\n".join(lines[:1] + lines[-200:]) + "\n", "utf-8")
    report = run(fixture_copy, settings)

    historical = report["historical_risk"]
    assert historical["status"] == "UNAVAILABLE"
    assert historical["reason"] == "INSUFFICIENT_HISTORY"
    assert historical["tail_metrics"] == [] and historical["daily_volatility"] is None
    assert any(w["code"] == "INSUFFICIENT_HISTORY" for w in report["warnings"])
    # Optional metric: its absence does not make the positions incomplete.
    assert report["completeness"]["status"] == "COMPLETE"
    assert report["exposure"]["gross_notional"] == "11615150.00"
