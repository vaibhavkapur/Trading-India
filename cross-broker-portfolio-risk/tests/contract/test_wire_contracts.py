"""Schema compatibility and boundary validation for every wire contract."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from cross_broker_risk.adapters import contracts as c
from cross_broker_risk.errors import ErrorCode, RiskEngineError
from tests.conftest import FIXTURE_ROOT, PROJECT_ROOT

DOCUMENTS = [
    ("brokers/zerodha_zr-main.v1.json", c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1),
    ("brokers/upstox_ux-main.v1.json", c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1),
    ("brokers/dhan_dh-main.v1.json", c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1),
    ("brokers/dhan_dh-main.unavailable.v1.json", c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1),
    ("reference/instruments.v1.json", c.InstrumentMasterV1, c.INSTRUMENT_MASTER_V1),
    ("reference/sectors.v1.json", c.SectorMapV1, c.SECTOR_MAP_V1),
    ("market/quotes_baseline.v1.json", c.QuoteSetV1, c.QUOTE_SET_V1),
    ("market/quotes_stale_energy.v1.json", c.QuoteSetV1, c.QUOTE_SET_V1),
    ("scenarios/baseline/manifest.json", c.ScenarioManifestV1, c.SCENARIO_MANIFEST_V1),
    ("scenarios/degraded/manifest.json", c.ScenarioManifestV1, c.SCENARIO_MANIFEST_V1),
]


def load(relative: str) -> dict[str, Any]:
    return json.loads((FIXTURE_ROOT / relative).read_text(encoding="utf-8"))


def parse(document: dict[str, Any], model: type, version: str):
    return c.parse_document(json.dumps(document).encode("utf-8"), model, version, "test-doc")


def rejected(document: dict[str, Any], model: type, version: str) -> RiskEngineError:
    with pytest.raises(RiskEngineError) as caught:
        parse(document, model, version)
    return caught.value


@pytest.mark.parametrize("relative, model, version", DOCUMENTS)
def test_every_fixture_document_satisfies_its_versioned_contract(relative, model, version):
    document = parse(load(relative), model, version)
    assert document.schema_version == version


def test_shipped_configuration_satisfies_its_contracts():
    for name, model, version in [
        ("risk-config.v1.json", c.RiskConfigV1, c.RISK_CONFIG_V1),
        ("stress-scenarios.v1.json", c.StressLibraryV1, c.STRESS_LIBRARY_V1),
    ]:
        raw = (PROJECT_ROOT / "config" / name).read_bytes()
        assert c.parse_document(raw, model, version, name).schema_version == version


@pytest.mark.parametrize("relative, model, version", DOCUMENTS)
def test_unknown_schema_version_is_reported_as_such(relative, model, version):
    document = load(relative)
    document["schema_version"] = version.replace(".v1", ".v2")
    assert rejected(document, model, version).code is ErrorCode.UNSUPPORTED_SCHEMA_VERSION


@pytest.mark.parametrize("relative, model, version", DOCUMENTS)
def test_unknown_fields_are_rejected(relative, model, version):
    document = load(relative)
    document["surprise"] = 1
    assert rejected(document, model, version).code is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b'"text"', b"\xff\xfe"])
def test_malformed_documents_are_invalid_input(raw):
    with pytest.raises(RiskEngineError) as caught:
        c.parse_document(raw, c.QuoteSetV1, c.QUOTE_SET_V1, "test-doc")
    assert caught.value.code is ErrorCode.INVALID_INPUT


# ---- money and time -------------------------------------------------------


def quotes_doc() -> dict[str, Any]:
    return load("market/quotes_baseline.v1.json")


@pytest.mark.parametrize("bad", [1500.5, "1.5e3", "NaN", "Infinity", "", "1,500.00", True, "-5"])
def test_prices_must_be_plain_positive_decimal_strings(bad):
    document = quotes_doc()
    document["quotes"][0]["last"] = bad
    assert rejected(document, c.QuoteSetV1, c.QUOTE_SET_V1).code is ErrorCode.INVALID_INPUT


def test_decimal_strings_are_parsed_exactly():
    document = quotes_doc()
    document["quotes"][0]["last"] = "1500.05"
    parsed = parse(document, c.QuoteSetV1, c.QUOTE_SET_V1)
    assert str(parsed.quotes[0].last) == "1500.05"


def test_timestamps_must_carry_a_timezone_and_are_normalised_to_utc():
    document = quotes_doc()
    document["quotes"][0]["receive_ts"] = "2026-11-27T09:29:56"
    assert rejected(document, c.QuoteSetV1, c.QUOTE_SET_V1).code is ErrorCode.INVALID_INPUT

    document["quotes"][0]["receive_ts"] = "2026-11-27T14:59:56+05:30"
    parsed = parse(document, c.QuoteSetV1, c.QUOTE_SET_V1)
    assert parsed.quotes[0].receive_ts.isoformat() == "2026-11-27T09:29:56+00:00"


def test_missing_optional_prices_stay_missing():
    document = quotes_doc()
    del document["quotes"][0]["last"]
    parsed = parse(document, c.QuoteSetV1, c.QUOTE_SET_V1)
    assert parsed.quotes[0].last is None
    assert parsed.to_domain()[parsed.quotes[0].instrument_id].last is None


def test_crossed_market_and_duplicate_quotes_are_rejected():
    crossed = quotes_doc()
    crossed["quotes"][0]["bid"], crossed["quotes"][0]["ask"] = "1501.00", "1500.00"
    assert rejected(crossed, c.QuoteSetV1, c.QUOTE_SET_V1).code is ErrorCode.INVALID_INPUT

    duplicate = quotes_doc()
    duplicate["quotes"].append(copy.deepcopy(duplicate["quotes"][0]))
    assert rejected(duplicate, c.QuoteSetV1, c.QUOTE_SET_V1).code is ErrorCode.INVALID_INPUT


# ---- broker snapshot ------------------------------------------------------


def snapshot_doc() -> dict[str, Any]:
    return load("brokers/zerodha_zr-main.v1.json")


def bad_snapshot(mutate) -> RiskEngineError:
    document = snapshot_doc()
    mutate(document)
    return rejected(document, c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1)


def test_quantity_unit_is_mandatory_for_net_positions():
    error = bad_snapshot(lambda d: d["positions"][0].pop("quantity_unit"))
    assert error.code is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize("quantity", [1.5, "100", None])
def test_quantities_must_be_integers(quantity):
    error = bad_snapshot(lambda d: d["positions"][0].update(quantity=quantity))
    assert error.code is ErrorCode.INVALID_INPUT


def test_negative_holdings_are_rejected():
    assert bad_snapshot(lambda d: d["holdings"][0].update(free_quantity=-1)).code is (
        ErrorCode.INVALID_INPUT
    )


def test_one_net_line_per_instrument():
    error = bad_snapshot(lambda d: d["positions"].append(copy.deepcopy(d["positions"][0])))
    assert "one net line per instrument" in error.message


def test_data_outside_declared_scope_is_rejected():
    error = bad_snapshot(lambda d: d.update(scope=["holdings"]))
    assert "not in scope" in error.message


def test_unavailable_snapshot_must_explain_itself_and_carry_no_data():
    def no_reason(d):
        d.update(status="UNAVAILABLE", scope=[], holdings=[], positions=[])

    def with_data(d):
        d.update(status="UNAVAILABLE", error_code="SOURCE_UNAVAILABLE")

    assert "error_code" in bad_snapshot(no_reason).message
    assert "must not carry data" in bad_snapshot(with_data).message


def test_error_code_on_an_ok_snapshot_is_rejected():
    assert bad_snapshot(lambda d: d.update(error_code="STALE_INPUT")).code is (
        ErrorCode.INVALID_INPUT
    )


def test_ingestion_cannot_precede_observation():
    error = bad_snapshot(lambda d: d.update(ingested_at="2026-11-27T09:00:00Z"))
    assert "ingested_at" in error.message


@pytest.mark.parametrize("alias", ["AB1234", "x", "has space", "zr_main!"])
def test_account_alias_must_look_like_an_alias(alias):
    assert bad_snapshot(lambda d: d.update(account_alias=alias)).code is ErrorCode.INVALID_INPUT


def test_snapshot_preserves_source_times_and_mode():
    snapshot = parse(snapshot_doc(), c.BrokerSnapshotV1, c.BROKER_SNAPSHOT_V1).to_domain()
    assert snapshot.source == "fixture:multi-broker-mcp-gateway"
    assert snapshot.mode.value == "fixture"
    assert snapshot.as_of.isoformat() == "2026-11-27T09:29:00+00:00"
    assert snapshot.ingested_at.isoformat() == "2026-11-27T09:29:02+00:00"
    assert snapshot.account.key == "zerodha:zr-main"


def test_validation_messages_do_not_echo_input_values():
    sentinel = "SENSITIVE-VALUE-9f3a"
    error = bad_snapshot(lambda d: d.update(account_alias=sentinel))
    assert sentinel not in error.message and sentinel not in str(error.details)


# ---- instrument master ----------------------------------------------------


def master_doc() -> dict[str, Any]:
    return load("reference/instruments.v1.json")


def bad_master(mutate) -> RiskEngineError:
    document = master_doc()
    mutate(document)
    return rejected(document, c.InstrumentMasterV1, c.INSTRUMENT_MASTER_V1)


def by_type(document: dict[str, Any], kind: str) -> dict[str, Any]:
    return next(i for i in document["instruments"] if i["instrument_type"] == kind)


def test_derivative_must_reference_a_known_cash_or_index_underlying():
    dangling = bad_master(lambda d: by_type(d, "FUTURE").update(underlying_id="NSE:EQ:GHOST"))
    assert "underlying is not in the master" in dangling.message

    def chain(d):
        future_id = by_type(d, "FUTURE")["instrument_id"]
        by_type(d, "OPTION").update(underlying_id=future_id)

    assert "must be cash or index" in bad_master(chain).message


@pytest.mark.parametrize("field", ["strike", "right"])
def test_option_requires_strike_and_right(field):
    assert "strike and right" in bad_master(lambda d: by_type(d, "OPTION").pop(field)).message


def test_derivative_requires_expiry_and_equity_requires_isin():
    assert "expiry" in bad_master(lambda d: by_type(d, "FUTURE").pop("expiry")).message
    assert "ISIN" in bad_master(lambda d: by_type(d, "EQUITY").pop("isin")).message


def test_cash_instruments_cannot_carry_a_lot_size():
    assert "lot_size 1" in bad_master(lambda d: by_type(d, "EQUITY").update(lot_size=50)).message


@pytest.mark.parametrize("lot", [0, -50, 2.5])
def test_lot_size_must_be_a_positive_integer(lot):
    assert bad_master(lambda d: by_type(d, "FUTURE").update(lot_size=lot)).code is (
        ErrorCode.INVALID_INPUT
    )


def test_duplicate_instrument_ids_are_rejected():
    error = bad_master(lambda d: d["instruments"].append(copy.deepcopy(d["instruments"][0])))
    assert "unique" in error.message


def test_economic_keys_follow_the_documented_rules():
    instruments = parse(master_doc(), c.InstrumentMasterV1, c.INSTRUMENT_MASTER_V1).to_domain()
    assert instruments["NSE:EQ:SYNBANK"].economic_key == "EQ:INE0SYNBK011"
    assert instruments["BSE:EQ:SYNBANK"].economic_key == "EQ:INE0SYNBK011"
    assert instruments["NSE:IDX:SYN50"].economic_key == "IDX:SYN50"
    future = instruments["NSE:FUT:SYN50:2026-12-29"]
    assert future.economic_key == future.instrument_id


# ---- stress library and config -------------------------------------------


def library_doc() -> dict[str, Any]:
    return json.loads((PROJECT_ROOT / "config" / "stress-scenarios.v1.json").read_text("utf-8"))


@pytest.mark.parametrize("shock", ["-1", "-1.5"])
def test_shock_that_destroys_the_price_is_rejected(shock):
    document = library_doc()
    document["scenarios"][0]["default_spot_shock"] = shock
    error = rejected(document, c.StressLibraryV1, c.STRESS_LIBRARY_V1)
    assert "-100%" in error.message


def test_duplicate_scenarios_and_float_shocks_are_rejected():
    duplicate = library_doc()
    duplicate["scenarios"].append(copy.deepcopy(duplicate["scenarios"][0]))
    assert rejected(duplicate, c.StressLibraryV1, c.STRESS_LIBRARY_V1).code is (
        ErrorCode.INVALID_INPUT
    )

    floaty = library_doc()
    floaty["scenarios"][0]["default_spot_shock"] = -0.1
    assert rejected(floaty, c.StressLibraryV1, c.STRESS_LIBRARY_V1).code is (
        ErrorCode.INVALID_INPUT
    )


def config_doc() -> dict[str, Any]:
    return json.loads((PROJECT_ROOT / "config" / "risk-config.v1.json").read_text("utf-8"))


@pytest.mark.parametrize(
    "path, value",
    [
        (("base_currency",), "USD"),
        (("valuation", "quote_stale_after_seconds"), 0),
        (("valuation", "risk_free_rate"), "6.5"),
        (("historical", "confidence_levels"), ["1.0"]),
        (("historical", "confidence_levels"), []),
        (("historical", "lookback_observations"), 5),
        (("limits", "max_sector_share"), "0"),
    ],
)
def test_invalid_configuration_values_are_rejected(path, value):
    document = config_doc()
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert rejected(document, c.RiskConfigV1, c.RISK_CONFIG_V1).code is ErrorCode.INVALID_INPUT
