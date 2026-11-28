"""Numerical accuracy: the engine against independently derived results.

``fixtures/expected/*.json`` holds hand arithmetic for the linear figures and
reference-model output for the option figures. These tests check the engine
against that file exactly, and separately re-derive the option and historical
figures with code that shares nothing with the engine (``tests/support``).
"""

from __future__ import annotations

import csv
import io
import math
import statistics
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

from tests.conftest import FIXTURE_ROOT, PROJECT_ROOT, expected
from tests.support import reference

D = Decimal

SPOT = D("24000.00")
RATE = D("0.065")
OPTIONS = {
    "zerodha:zr-main/OPTION/NSE:OPT:SYN50:2026-12-29:24500:CE": (
        "CE",
        D("210.00"),
        D("24500"),
        D("-50"),
    ),
    "dhan:dh-main/OPTION/NSE:OPT:SYN50:2026-12-29:23500:PE": (
        "PE",
        D("150.00"),
        D("23500"),
        D("100"),
    ),
}
SHOCKS = {
    "SCN-EQ-DOWN-10": (D("-0.10"), D("0.05")),
    "SCN-EQ-UP-10": (D("0.10"), D("-0.02")),
    "SCN-FIN-DOWN-15": (D("0"), D("0")),  # SYN50 is not in FINANCIALS
}


def by_id(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["position_id"]: p for p in report["positions"]}


# ---- engine against the expected-results fixtures --------------------------


def test_baseline_position_notionals(baseline_report):
    want = expected("baseline")["position_notionals"]
    assert {pid: p["notional"] for pid, p in by_id(baseline_report).items()} == want


def test_baseline_exposure_totals(baseline_report):
    want = expected("baseline")["exposure"]
    exposure = baseline_report["exposure"]
    for field in (
        "gross_notional",
        "net_notional",
        "gross_notional_after_contract_netting",
        "gross_delta_exposure",
        "net_delta_exposure",
        "netted_delta_by_underlying",
        "pledged_collateral_value",
    ):
        assert exposure[field] == want[field], field
    uncertainty = exposure["valuation_uncertainty"]
    assert uncertainty["known_amount"] == want["valuation_uncertainty_known"]
    assert (
        uncertainty["positions_with_unknown_uncertainty"]
        == (want["positions_with_unknown_uncertainty"])
    )


@pytest.mark.parametrize("name", ["baseline", "degraded"])
def test_net_delta_by_underlying(name, request):
    report = request.getfixturevalue(f"{name}_report")
    got = {
        u["underlying_key"]: u["delta_exposure"]["net"] for u in report["exposure"]["by_underlying"]
    }
    assert got == expected(name)["net_delta_by_underlying"]


def test_baseline_sector_concentration(baseline_report):
    got = {
        s["sector"]: s["share_of_netted_delta"] for s in baseline_report["exposure"]["by_sector"]
    }
    assert got == expected("baseline")["share_by_sector"]
    assert sum(D(v) for v in got.values()) == D("1.000000")


def test_baseline_option_greeks(baseline_report):
    want = expected("baseline")["options"]
    positions = by_id(baseline_report)
    for position_id in OPTIONS:
        got = positions[position_id]
        assert got["time_to_expiry_years"] == want["time_to_expiry_years"]
        for field in ("implied_vol", "delta", "delta_exposure"):
            assert got[field] == want[position_id][field], f"{position_id}/{field}"


@pytest.mark.parametrize("name", ["baseline", "degraded"])
def test_limit_breaches(name, request):
    report = request.getfixturevalue(f"{name}_report")
    got = [
        {k: b[k] for k in ("limit_id", "scope", "observed", "threshold")}
        for b in report["limits"]["breaches"]
    ]
    assert got == expected(name)["limit_breaches"]


@pytest.mark.parametrize("name", ["baseline", "degraded"])
def test_completeness_and_warning_codes(name, request):
    report = request.getfixturevalue(f"{name}_report")
    want = expected(name)
    assert report["completeness"]["status"] == want["completeness"]
    assert [w["code"] for w in report["warnings"]] == want["warning_codes"]


def test_degraded_totals_staleness_and_limit_counts(degraded_report):
    want = expected("degraded")
    for field, value in want["exposure"].items():
        assert degraded_report["exposure"][field] == value, field

    missing = [
        f"{a['broker']}:{a['account_alias']}"
        for a in degraded_report["accounts"]
        if a["status"] == "MISSING"
    ]
    assert missing == want["missing_accounts"]

    stale = [p for p in degraded_report["positions"] if p["price"]["status"] == "STALE"]
    assert [p["position_id"] for p in stale] == want["stale"]["positions"]
    assert stale[0]["price"]["age_seconds"] == want["stale"]["price_age_seconds"]
    assert (
        degraded_report["freshness"]["stale_price_gross_notional"]
        == (want["stale"]["stale_price_gross_notional"])
    )
    assert degraded_report["limits"]["summary"] == want["limit_status_counts"]


# ---- hand arithmetic, spelled out ------------------------------------------


def test_time_to_expiry_is_act_365_to_1530_ist():
    # 2026-11-27 15:00 IST to 2026-12-29 15:30 IST = 32 days and 30 minutes.
    seconds = 32 * 86400 + 30 * 60
    years = (D(seconds) / D(365 * 86400)).quantize(D("0.00000001"))
    assert str(years) == expected("baseline")["options"]["time_to_expiry_years"]


def test_baseline_gross_notional_adds_up_by_hand():
    lines = [
        200 * D("1500.00"),  # Zerodha SYNBANK free
        100 * D("1500.00"),  # Zerodha SYNBANK pledged
        150 * D("2400.00"),  # Zerodha SYNENRG
        100 * D("24100.00"),  # Zerodha long December future
        50 * D("24000.00"),  # Zerodha short call, on underlying spot
        50 * D("1499.00"),  # Upstox SYNBANK on BSE
        80 * D("3200.00"),  # Upstox SYNTECH
        100 * D("24100.00"),  # Upstox short December future
        50 * D("24220.00"),  # Upstox long January future
        300 * D("800.00"),  # Dhan SYNPHAR
        100 * D("24000.00"),  # Dhan long put, on underlying spot
        400 * D("1508.00"),  # Dhan short SYNBANK future
    ]
    assert sum(lines) == D(expected("baseline")["exposure"]["gross_notional"])


def test_baseline_known_uncertainty_adds_up_by_hand():
    half_spreads = [
        300 * D("0.50"),  # SYNBANK NSE, free and pledged
        150 * D("1.00"),  # SYNENRG
        100 * D("1.00"),  # December future, long leg
        50 * D("1.00"),  # call
        50 * D("1.00"),  # SYNBANK BSE
        80 * D("1.00"),  # SYNTECH
        100 * D("1.00"),  # December future, short leg
        50 * D("2.00"),  # January future
        100 * D("1.00"),  # put
        400 * D("0.50"),  # SYNBANK future
    ]  # SYNPHAR has no two-sided quote: its uncertainty is unknown, not zero.
    assert sum(half_spreads) == D(expected("baseline")["exposure"]["valuation_uncertainty_known"])


# ---- options re-derived from the independent reference ---------------------


def test_expected_option_figures_come_from_the_independent_reference():
    want = expected("baseline")["options"]
    t = D(want["time_to_expiry_years"])
    for position_id, (right, premium, strike, units) in OPTIONS.items():
        derived = reference.option_reference(right, premium, SPOT, strike, t, RATE, units)
        for field, value in derived.items():
            assert str(value) == want[position_id][field], f"{position_id}/{field}"


def test_expected_option_stress_figures_come_from_the_independent_reference():
    want = expected("baseline")
    t = D(want["options"]["time_to_expiry_years"])
    for scenario_id, (spot_shock, iv_shift) in SHOCKS.items():
        total = D("0")
        for position_id, (right, _, strike, units) in OPTIONS.items():
            iv = D(want["options"][position_id]["implied_vol"])
            pnl = reference.option_stress_pnl(
                right, iv, SPOT, strike, t, RATE, units, spot_shock, iv_shift
            )
            assert (
                str(pnl) == (want["stress"][scenario_id]["option_pnl_by_position"][position_id])
            ), f"{scenario_id}/{position_id}"
            total += pnl
        assert str(total) == want["stress"][scenario_id]["option_pnl"]


def test_implied_volatility_reprices_the_quoted_premium(baseline_report):
    positions = by_id(baseline_report)
    for position_id, (right, premium, strike, _) in OPTIONS.items():
        got = positions[position_id]
        price, _ = reference.bs_price_delta(
            right,
            float(SPOT),
            float(strike),
            float(got["time_to_expiry_years"]),
            float(RATE),
            float(got["implied_vol"]),
        )
        # Volatility is quantised to 6 dp, so the round trip is close, not exact.
        assert price == pytest.approx(float(premium), abs=0.005)


# ---- historical risk re-derived in plain Python ----------------------------


def _independent_historical(net_delta: dict[str, Decimal], window: int) -> dict[str, Any]:
    closes: dict[str, dict[str, float]] = {}
    raw = (FIXTURE_ROOT / "market" / "closes_daily.csv").read_text(encoding="utf-8")
    for row in csv.DictReader(io.StringIO(raw)):
        closes.setdefault(row["economic_key"], {})[row["date"]] = float(row["close"])

    dates = sorted(set.intersection(*(set(series) for series in closes.values())))
    pnl = []
    for previous, current in zip(dates[:-1], dates[1:]):
        pnl.append(
            math.fsum(
                float(exposure) * (closes[key][current] / closes[key][previous] - 1.0)
                for key, exposure in net_delta.items()
            )
        )
    pnl = pnl[-window:]
    worst_first = sorted(pnl)

    def tail(confidence: str) -> tuple[int, float, float]:
        k = math.ceil(Fraction(window) * (1 - Fraction(confidence)))
        return k, -worst_first[k - 1], -math.fsum(worst_first[:k]) / k

    return {
        "start": dates[-window],
        "end": dates[-1],
        "daily_vol": statistics.stdev(pnl),
        "0.95": tail("0.95"),
        "0.99": tail("0.99"),
    }


@pytest.mark.parametrize("name", ["baseline", "degraded"])
def test_historical_risk_matches_an_independent_recomputation(name, request):
    report = request.getfixturevalue(f"{name}_report")
    historical = report["historical_risk"]
    assert historical["status"] == "COMPUTED"
    assert historical["observations"] == 250

    net_delta = {k: D(v) for k, v in expected(name)["net_delta_by_underlying"].items()}
    want = _independent_historical(net_delta, 250)

    assert historical["window_start"] == want["start"]
    assert historical["window_end"] == want["end"] == "2026-11-26"
    assert float(historical["daily_volatility"]) == pytest.approx(want["daily_vol"], abs=0.006)
    assert float(historical["annualised_volatility"]) == pytest.approx(
        want["daily_vol"] * math.sqrt(252), abs=0.006
    )
    for metric in historical["tail_metrics"]:
        k, var, shortfall = want[metric["confidence"]]
        assert metric["tail_observations"] == k
        assert float(metric["value_at_risk"]) == pytest.approx(var, abs=0.006)
        assert float(metric["expected_shortfall"]) == pytest.approx(shortfall, abs=0.006)
        assert float(metric["expected_shortfall"]) >= float(metric["value_at_risk"])


def test_historical_tail_sizes_for_250_observations(baseline_report):
    sizes = {
        m["confidence"]: m["tail_observations"]
        for m in baseline_report["historical_risk"]["tail_metrics"]
    }
    assert sizes == {"0.95": 13, "0.99": 3}  # ceil(12.5) and ceil(2.5)


# ---- the published example --------------------------------------------------


@pytest.mark.parametrize("name", ["baseline", "degraded"])
def test_published_example_report_is_current(name, request):
    import json

    report = request.getfixturevalue(f"{name}_report")
    path = PROJECT_ROOT / "examples" / f"risk_report.{name}.json"
    assert json.loads(path.read_text(encoding="utf-8")) == report, (
        f"{path.name} is out of date; run `make examples`"
    )
