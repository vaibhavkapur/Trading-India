"""The six scenarios the plan requires, each proven on the synthetic fixtures.

    1. offsetting positions net only economically equivalent contracts
    2. gross exposure retained separately
    3. derivative multiplier correct
    4. stale price flagged
    5. missing broker makes aggregate partial
    6. shock results match fixtures

Expected money values are written out as hand arithmetic on the fixture
inputs, so a failure points at the rule that broke.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from tests.conftest import expected, provider_for

D = Decimal

DEC_FUT = "NSE:FUT:SYN50:2026-12-29"
JAN_FUT = "NSE:FUT:SYN50:2027-01-28"
BANK_FUT = "NSE:FUT:SYNBANK:2026-12-29"
BANK_CASH = "EQ:INE0SYNBK011"
CALL = "NSE:OPT:SYN50:2026-12-29:24500:CE"
PUT = "NSE:OPT:SYN50:2026-12-29:23500:PE"


def group(report: dict[str, Any], key: str) -> dict[str, Any]:
    return next(g for g in report["exposure"]["contract_groups"] if g["economic_key"] == key)


def position(report: dict[str, Any], position_id: str) -> dict[str, Any]:
    return next(p for p in report["positions"] if p["position_id"] == position_id)


def stress(report: dict[str, Any], scenario_id: str) -> dict[str, Any]:
    return next(r for r in report["stress"]["results"] if r["scenario_id"] == scenario_id)


def edit(root: Path, relative: str, mutate) -> None:
    path = root / relative
    document = json.loads(path.read_text("utf-8"))
    mutate(document)
    path.write_text(json.dumps(document), "utf-8")


def run(root: Path, settings, scenario: str = "baseline") -> dict[str, Any]:
    engine, provider = provider_for(root, settings)
    return engine.run(provider.load(scenario))


# ---- 1. offsetting positions net only economically equivalent contracts ----


def test_scenario_1_same_contract_at_two_brokers_offsets(baseline_report):
    # Zerodha is long 100 units of the December future, Upstox is short 100.
    december = group(baseline_report, DEC_FUT)
    assert december["net_units"] == "0"
    assert december["fully_offset"] is True
    assert december["accounts"] == ["upstox:ux-main", "zerodha:zr-main"]
    assert december["notional"]["long"] == "2410000.00"
    assert december["notional"]["short"] == "-2410000.00"
    assert december["notional"]["net"] == "0.00"


def test_scenario_1_same_isin_on_two_exchanges_nets_as_one_holding(baseline_report):
    # 200 free + 100 pledged on NSE at Zerodha, 50 on BSE at Upstox.
    bank = group(baseline_report, BANK_CASH)
    assert bank["net_units"] == "350"
    assert bank["accounts"] == ["upstox:ux-main", "zerodha:zr-main"]
    assert bank["notional"]["net"] == "524950.00"  # 300 x 1500.00 + 50 x 1499.00


def test_scenario_1_different_expiries_are_not_netted(baseline_report):
    # The long January future does not reduce the December pair or vice versa.
    january = group(baseline_report, JAN_FUT)
    assert january["net_units"] == "50" and january["fully_offset"] is False
    assert january["notional"]["net"] == "1211000.00"


def test_scenario_1_future_is_not_netted_against_its_cash_underlying(baseline_report):
    # Short 400 SYNBANK futures against 350 SYNBANK shares: economically
    # related, but not the same contract, so both stay on the book in full.
    assert group(baseline_report, BANK_FUT)["notional"]["net"] == "-603200.00"
    assert group(baseline_report, BANK_CASH)["notional"]["net"] == "524950.00"
    # The hedge shows up where it belongs, in delta exposure by underlying.
    underlying = next(
        u for u in baseline_report["exposure"]["by_underlying"] if u["underlying_key"] == BANK_CASH
    )
    assert underlying["delta_exposure"]["net"] == "-78250.00"  # 524950.00 - 603200.00


def test_scenario_1_call_and_put_on_the_same_underlying_are_separate_contracts(baseline_report):
    assert group(baseline_report, CALL)["fully_offset"] is False
    assert group(baseline_report, PUT)["fully_offset"] is False
    keys = [g["economic_key"] for g in baseline_report["exposure"]["contract_groups"]]
    assert len(keys) == len(set(keys)) == 9


def test_scenario_1_moving_one_leg_to_another_expiry_removes_the_offset(fixture_copy, settings):
    def roll_short_leg(d):
        # Upstox: short 100 December and long 50 January becomes short 50 January.
        d["positions"] = [
            {
                "instrument_id": JAN_FUT,
                "quantity": -50,
                "quantity_unit": "UNITS",
                "reported_lot_size": 50,
            }
        ]

    edit(fixture_copy, "brokers/upstox_ux-main.v1.json", roll_short_leg)
    report = run(fixture_copy, settings)
    assert group(report, DEC_FUT)["fully_offset"] is False
    assert group(report, DEC_FUT)["notional"]["net"] == "2410000.00"
    assert group(report, JAN_FUT)["notional"]["net"] == "-1211000.00"
    # Nothing nets: 2410000 + 1211000 stay in the after-netting gross figure.
    assert (
        report["exposure"]["gross_notional"]
        == (report["exposure"]["gross_notional_after_contract_netting"])
    )


# ---- 2. gross exposure retained separately ---------------------------------


def test_scenario_2_gross_keeps_both_legs_of_the_offsetting_pair(baseline_report):
    exposure = baseline_report["exposure"]
    assert exposure["gross_notional"] == "11615150.00"
    assert exposure["gross_notional_after_contract_netting"] == "6795150.00"
    assert exposure["net_notional"] == "3188750.00"
    # The fully offset pair contributes nothing to net and 2 x 2410000 to gross.
    assert D(exposure["gross_notional"]) - D(
        exposure["gross_notional_after_contract_netting"]
    ) == D("4820000.00")


def test_scenario_2_gross_is_the_sum_of_absolute_line_notionals(baseline_report):
    lines = [D(p["notional"]) for p in baseline_report["positions"]]
    assert len(lines) == 12
    assert sum(abs(n) for n in lines) == D(baseline_report["exposure"]["gross_notional"])
    assert sum(lines) == D(baseline_report["exposure"]["net_notional"])


def test_scenario_2_gross_net_and_delta_measures_are_reported_side_by_side(baseline_report):
    exposure = baseline_report["exposure"]
    gross = D(exposure["gross_notional"])
    after_netting = D(exposure["gross_notional_after_contract_netting"])
    assert gross >= after_netting >= abs(D(exposure["net_notional"]))
    assert D(exposure["gross_delta_exposure"]) >= D(exposure["netted_delta_by_underlying"])
    assert D(exposure["netted_delta_by_underlying"]) >= abs(D(exposure["net_delta_exposure"]))

    by_account = exposure["notional_by_account"]
    assert sum(D(b["gross"]) for b in by_account.values()) == gross
    assert by_account["zerodha:zr-main"]["gross"] == "4420000.00"
    assert by_account["upstox:ux-main"]["gross"] == "3951950.00"
    assert by_account["dhan:dh-main"]["gross"] == "3243200.00"


def test_scenario_2_holdings_pledged_collateral_and_derivatives_stay_distinct(baseline_report):
    by_kind = baseline_report["exposure"]["notional_by_kind"]
    assert by_kind["HOLDING"]["gross"] == "1230950.00"
    assert by_kind["PLEDGED_COLLATERAL"]["gross"] == "150000.00"
    assert by_kind["FUTURE"]["gross"] == "6634200.00"
    assert by_kind["OPTION"]["gross"] == "3600000.00"
    assert baseline_report["exposure"]["pledged_collateral_value"] == "150000.00"

    pledged = position(baseline_report, "zerodha:zr-main/PLEDGED_COLLATERAL/NSE:EQ:SYNBANK")
    free = position(baseline_report, "zerodha:zr-main/HOLDING/NSE:EQ:SYNBANK")
    assert (pledged["qty"], free["qty"]) == ("100", "200")


# ---- 3. derivative multiplier correct --------------------------------------


def test_scenario_3_units_reported_by_one_broker_become_lots_times_lot_size(baseline_report):
    # Zerodha reports 100 units with a lot size of 50.
    future = position(baseline_report, f"zerodha:zr-main/FUTURE/{DEC_FUT}")
    assert (future["qty"], future["multiplier"], future["units"]) == ("2", "50", "100")
    assert future["notional"] == "2410000.00"  # 2 x 50 x 24100.00


def test_scenario_3_lots_reported_by_another_broker_use_the_master_lot_size(baseline_report):
    # Dhan reports -1 lot of the SYNBANK future (lot 400) and +2 lots of the put (lot 50).
    bank = position(baseline_report, f"dhan:dh-main/FUTURE/{BANK_FUT}")
    assert (bank["qty"], bank["multiplier"], bank["units"]) == ("-1", "400", "-400")
    assert bank["notional"] == "-603200.00"  # -1 x 400 x 1508.00

    put = position(baseline_report, f"dhan:dh-main/OPTION/{PUT}")
    assert (put["qty"], put["multiplier"], put["units"]) == ("2", "50", "100")
    assert put["notional"] == "2400000.00"  # 2 x 50 x 24000.00 (underlying spot)


def test_scenario_3_cash_equity_has_multiplier_one(baseline_report):
    holding = position(baseline_report, "upstox:ux-main/HOLDING/NSE:EQ:SYNTECH")
    assert (holding["qty"], holding["multiplier"], holding["units"]) == ("80", "1", "80")
    assert holding["notional"] == "256000.00"


def test_scenario_3_option_delta_exposure_uses_the_multiplier(baseline_report):
    call = position(baseline_report, f"zerodha:zr-main/OPTION/{CALL}")
    # -1 lot x 50 x delta 0.352505 x spot 24000.00
    assert D(call["units"]) * D(call["delta"]) * D("24000.00") == D("-423006.00")
    assert call["delta_exposure"] == "-423006.00"


def test_scenario_3_disagreeing_lot_size_is_rejected_not_guessed(fixture_copy, settings):
    def wrong_lot(d):
        d["positions"][0]["reported_lot_size"] = 25

    edit(fixture_copy, "brokers/zerodha_zr-main.v1.json", wrong_lot)
    report = run(fixture_copy, settings)

    rejected = report["rejected_positions"]
    assert [(r["instrument_id"], r["code"]) for r in rejected] == [(DEC_FUT, "MULTIPLIER_MISMATCH")]
    assert all(p["position_id"] != f"zerodha:zr-main/FUTURE/{DEC_FUT}" for p in report["positions"])
    assert report["completeness"]["status"] == "PARTIAL"
    assert report["exposure"]["gross_notional"] == "9205150.00"  # 11615150 - 2410000


def test_scenario_3_units_that_are_not_whole_lots_are_rejected(fixture_copy, settings):
    def odd_units(d):
        d["positions"][0]["quantity"] = 75

    edit(fixture_copy, "brokers/zerodha_zr-main.v1.json", odd_units)
    report = run(fixture_copy, settings)
    assert [r["code"] for r in report["rejected_positions"]] == ["LOT_QUANTITY_MISMATCH"]
    assert report["completeness"]["status"] == "PARTIAL"


# ---- 4. stale price flagged -------------------------------------------------

ENERGY = "zerodha:zr-main/HOLDING/NSE:EQ:SYNENRG"


def test_scenario_4_stale_price_is_flagged_on_the_position(degraded_report):
    energy = position(degraded_report, ENERGY)
    assert energy["price"]["status"] == "STALE"
    assert energy["price"]["age_seconds"] == 2700  # 08:45:00Z to 09:30:00Z
    assert energy["flags"] == ["PRICE_STALE"]


def test_scenario_4_stale_price_is_used_and_disclosed_not_dropped_or_zeroed(degraded_report):
    energy = position(degraded_report, ENERGY)
    assert energy["valued"] is True
    assert energy["notional"] == "360000.00"  # 150 x 2400.00, the last known price

    freshness = degraded_report["freshness"]
    assert freshness["stale_price_positions"] == 1
    assert freshness["stale_price_gross_notional"] == "360000.00"
    assert freshness["oldest_price_age_seconds"] == 2700
    assert freshness["quote_stale_after_seconds"] == 120


def test_scenario_4_stale_price_raises_a_report_warning(degraded_report):
    warnings = [w for w in degraded_report["warnings"] if w["code"] == "PRICE_STALE"]
    assert [w["scope"] for w in warnings] == [f"position:{ENERGY}"]
    assert "2700s old" in warnings[0]["message"]


def test_scenario_4_fresh_prices_raise_no_staleness_flag(baseline_report):
    assert baseline_report["freshness"]["stale_price_positions"] == 0
    assert baseline_report["freshness"]["oldest_price_age_seconds"] == 5
    assert all(p["price"]["status"] == "FRESH" for p in baseline_report["positions"])
    assert all(w["code"] != "PRICE_STALE" for w in baseline_report["warnings"])


def test_scenario_4_stale_underlying_price_flags_the_options_that_depend_on_it(
    fixture_copy, settings
):
    def age_index(d):
        for quote in d["quotes"]:
            if quote["instrument_id"] == "NSE:IDX:SYN50":
                quote.update(exchange_ts="2026-11-27T09:00:00Z", receive_ts="2026-11-27T09:00:01Z")

    edit(fixture_copy, "market/quotes_baseline.v1.json", age_index)
    report = run(fixture_copy, settings)
    flagged = sorted(
        p["instrument_id"] for p in report["positions"] if "UNDERLYING_PRICE_STALE" in p["flags"]
    )
    assert flagged == [PUT, CALL]
    assert report["freshness"]["stale_price_positions"] == 2


# ---- 5. missing broker makes aggregate partial -----------------------------


def test_scenario_5_report_is_marked_partial_and_names_the_missing_account(degraded_report):
    completeness = degraded_report["completeness"]
    assert completeness["status"] == "PARTIAL"
    assert (completeness["expected_accounts"], completeness["complete_accounts"]) == (3, 2)
    assert completeness["missing_accounts"] == 1
    assert {"code": "SOURCE_UNAVAILABLE", "scope": "account:dhan:dh-main"} in (
        completeness["reasons"]
    )

    dhan = next(a for a in degraded_report["accounts"] if a["broker"] == "dhan")
    assert dhan["status"] == "MISSING" and dhan["reasons"] == ["SOURCE_UNAVAILABLE"]


def test_scenario_5_totals_cover_only_the_accounts_that_reported(degraded_report):
    exposure = degraded_report["exposure"]
    # Zerodha 4420000.00 + Upstox 3951950.00; Dhan's 3243200.00 is absent, not zero-filled.
    assert exposure["gross_notional"] == "8371950.00"
    assert sorted(exposure["notional_by_account"]) == ["upstox:ux-main", "zerodha:zr-main"]
    assert all(not p["position_id"].startswith("dhan:") for p in degraded_report["positions"])


def test_scenario_5_no_limit_is_reported_ok_on_a_partial_book(degraded_report):
    limits = degraded_report["limits"]
    assert limits["summary"]["OK"] == 0
    assert limits["summary"]["INDETERMINATE"] > 0
    assert all(check["evaluated_on_partial_data"] for check in limits["checks"])
    # A breach seen on partial data is still a breach, and says so.
    assert limits["breaches"] and all(b["evaluated_on_partial_data"] for b in limits["breaches"])


def test_scenario_5_dependent_metrics_carry_the_partial_marker(degraded_report):
    assert degraded_report["historical_risk"]["based_on_partial_data"] is True
    warning = next(w for w in degraded_report["warnings"] if w["code"] == "SOURCE_UNAVAILABLE")
    assert warning["affects_completeness"] is True


def test_scenario_5_complete_book_is_marked_complete(baseline_report):
    completeness = baseline_report["completeness"]
    assert completeness["status"] == "COMPLETE"
    assert (completeness["expected_accounts"], completeness["complete_accounts"]) == (3, 3)
    assert completeness["reasons"] == []
    assert baseline_report["limits"]["summary"]["INDETERMINATE"] == 0


# ---- 6. shock results match fixtures ---------------------------------------


def _assert_stress_matches(report: dict[str, Any], name: str) -> None:
    want = expected(name)["stress"]
    assert [r["scenario_id"] for r in report["stress"]["results"]] == list(want)
    for scenario_id, figures in want.items():
        result = stress(report, scenario_id)
        assert result["complete"] is True
        for field in ("linear_pnl", "option_pnl", "total_pnl"):
            assert result[field] == figures[field], f"{name}/{scenario_id}/{field}"
        for position_id, pnl in figures.get("option_pnl_by_position", {}).items():
            assert result["pnl_by_position"][position_id] == pnl


def test_scenario_6_baseline_shock_results_match_the_expected_fixture(baseline_report):
    _assert_stress_matches(baseline_report, "baseline")


def test_scenario_6_degraded_shock_results_match_the_expected_fixture(degraded_report):
    _assert_stress_matches(degraded_report, "degraded")


def test_scenario_6_linear_positions_move_by_notional_times_shock(baseline_report):
    down = stress(baseline_report, "SCN-EQ-DOWN-10")
    for item in baseline_report["positions"]:
        if item["kind"] == "OPTION":
            continue
        want = (D(item["notional"]) * D("-0.10")).quantize(D("0.01"))
        assert D(down["pnl_by_position"][item["position_id"]]) == want


def test_scenario_6_sector_shock_touches_only_that_sector(baseline_report):
    financials = stress(baseline_report, "SCN-FIN-DOWN-15")
    moved = {k: v for k, v in financials["pnl_by_position"].items() if D(v) != 0}
    assert moved == {
        "zerodha:zr-main/HOLDING/NSE:EQ:SYNBANK": "-45000.00",  # 300000.00 x -15%
        "zerodha:zr-main/PLEDGED_COLLATERAL/NSE:EQ:SYNBANK": "-22500.00",
        "upstox:ux-main/HOLDING/BSE:EQ:SYNBANK": "-11242.50",
        f"dhan:dh-main/FUTURE/{BANK_FUT}": "90480.00",  # short 603200.00 x -15%
    }
    assert financials["total_pnl"] == "11737.50"


def test_scenario_6_totals_reconcile_to_positions_accounts_and_underlyings(baseline_report):
    for result in baseline_report["stress"]["results"]:
        total = D(result["total_pnl"])
        assert sum(D(v) for v in result["pnl_by_position"].values()) == total
        assert sum(D(v) for v in result["pnl_by_account"].values()) == total
        assert sum(D(v) for v in result["pnl_by_underlying"].values()) == total
        assert D(result["linear_pnl"]) + D(result["option_pnl"]) == total
