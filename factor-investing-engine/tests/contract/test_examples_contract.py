"""The committed examples must be what the code produces today, not a stale copy."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from typing import Any, Dict, List

from conftest import ROOT
from factor_engine.services.pipeline import Context
from factor_engine.services.reporting import render_markdown
from factor_engine.services.simulation import SimulationResult

EXAMPLES = ROOT / "examples"


def differences(expected: Any, actual: Any, path: str = "$") -> List[str]:
    """Paths at which two JSON documents differ. Floats may differ in the last few digits
    (summation order can vary between platforms); everything else must be identical."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        found = [f"{path}: keys differ" for _ in [0] if set(expected) != set(actual)]
        for key in sorted(set(expected) & set(actual)):
            found += differences(expected[key], actual[key], f"{path}.{key}")
        return found
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return [f"{path}: length {len(expected)} != {len(actual)}"]
        found = []
        for index, (left, right) in enumerate(zip(expected, actual)):
            found += differences(left, right, f"{path}[{index}]")
        return found
    if isinstance(expected, float) or isinstance(actual, float):
        both_numbers = all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in (expected, actual)
        )
        close = both_numbers and math.isclose(expected, actual, rel_tol=1e-9, abs_tol=1e-12)
        return [] if close else [f"{path}: {expected!r} != {actual!r}"]
    return [] if expected == actual else [f"{path}: {expected!r} != {actual!r}"]


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_comparison_helper_notices_differences() -> None:
    document = {"a": [1, 2.0, {"b": "x"}], "c": None}
    assert differences(document, json.loads(json.dumps(document))) == []
    assert differences(document, {"a": [1, 2.0 + 1e-13, {"b": "x"}], "c": None}) == []
    assert differences(document, {"a": [1, 2.1, {"b": "x"}], "c": None}) == ["$.a[1]: 2.0 != 2.1"]
    assert differences(document, {"a": [2, 2.0, {"b": "x"}], "c": None}) == ["$.a[0]: 1 != 2"]
    assert differences(document, {"a": [1, 2.0, {"b": "y"}], "c": None}) != []
    assert differences(document, {"a": [1, 2.0], "c": None}) != []
    assert differences(document, {"a": [1, 2.0, {"b": "x"}]}) != []


def test_sample_report_matches_a_fresh_run(report: Dict[str, Any]) -> None:
    committed = load(EXAMPLES / "sample_report" / "report.json")
    assert differences(committed, report) == [], "run `make examples` to refresh"
    # Exact fields that identify the run are identical, not merely close.
    for key in ("report_id", "config_sha256", "schema_version", "summary"):
        assert committed[key] == report[key]


def test_sample_markdown_report_matches_a_fresh_run(report: Dict[str, Any]) -> None:
    committed = (EXAMPLES / "sample_report" / "report.md").read_text(encoding="utf-8")
    assert committed == render_markdown(report), "run `make examples` to refresh"


def test_worked_example_matches_the_script(context: Context, baseline: SimulationResult) -> None:
    spec = importlib.util.spec_from_file_location("worked_example", EXAMPLES / "worked_example.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    committed = load(EXAMPLES / "worked_example.json")
    assert differences(committed, module.build(context, baseline)) == []


def test_worked_example_numbers_are_internally_consistent() -> None:
    example = load(EXAMPLES / "worked_example.json")

    restated = example["restated_fundamental"]
    before, after = restated["signal_before_release"], restated["signal_after_release"]
    for side in (before, after):
        assert (
            sum(q["net_profit_paise"] for q in side["quarters_used"])
            == (side["ttm_net_profit_paise"])
        )
        assert side["close_paise"] * side["shares_outstanding"] == side["market_cap_paise"]
        assert side["earnings_yield"] == side["ttm_net_profit_paise"] / side["market_cap_paise"]
        assert side["engine_observation"]["value"] == side["earnings_yield"]
        assert all(q["released_at_utc"] <= side["decision_time_utc"] for q in side["quarters_used"])
    march = {
        side["signal_date"]: next(
            q for q in side["quarters_used"] if q["fiscal_period_end"] == "2021-03-31"
        )
        for side in (before, after)
    }
    assert march["2021-08-31"]["revision"] == 0 and march["2021-09-30"]["revision"] == 1
    assert march["2021-09-30"]["net_profit_paise"] == restated["restated_row"]["net_profit_paise"]
    assert restated["restated_row"]["published_at_utc"] > before["decision_time_utc"]

    ledger = example["first_rebalance_ledger"]
    assert sum(ledger["costs_paise"].values()) == ledger["total_cost_paise"]
    assert (
        ledger["cash_before_paise"]
        + ledger["sell_notional_paise"]
        - ledger["buy_notional_paise"]
        - ledger["total_cost_paise"]
        == ledger["cash_after_paise"]
    )
    assert ledger["nav_before_paise"] - ledger["total_cost_paise"] == ledger["nav_after_paise"]
    fill = ledger["largest_fill"]
    assert fill["quantity"] * fill["price_paise"] == fill["notional_paise"]
    assert fill["price_paise"] % 5 == 0

    portfolio = example["demo_date_portfolio"]
    assert portfolio["invested_ppm"] + portfolio["cash_ppm"] == portfolio["total_ppm"] == 1_000_000
    assert sum(portfolio["sector_weights_ppm"].values()) == portfolio["invested_ppm"]
    assert max(portfolio["five_largest_ppm"].values()) <= portfolio["name_cap_ppm"]
    assert max(portfolio["sector_weights_ppm"].values()) <= portfolio["sector_cap_ppm"]
    assert portfolio["planned_one_way_turnover"] <= portfolio["turnover_cap"]
