"""The exported report and the versioned output contracts, on the committed fixture."""

from __future__ import annotations

import json
import math
from datetime import date
from typing import Any, Dict

import polars as pl
import pytest

from factor_engine import __version__
from factor_engine.assumptions import ASSUMPTIONS, DESIGN, FIXTURE, NOT_PERFORMED, UNVERIFIED
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import CONTRACT_SCHEMA_VERSION
from factor_engine.domain.costs import COST_COMPONENTS
from factor_engine.domain.money import PPM
from factor_engine.services.pipeline import GROSS, Context
from factor_engine.services.reporting import (
    DISCLAIMER,
    REPORT_SCHEMA_VERSION,
    attribution_table,
    build_report,
    nav_table,
    observations_table,
    rankings_table,
    render_markdown,
    trades_table,
    weights_table,
)
from factor_engine.services.simulation import SimulationResult
from factor_engine.services.walkforward import BASELINE

TOP_LEVEL_KEYS = {
    "schema_version",
    "contract_schema_version",
    "report_id",
    "engine_version",
    "trading_mode",
    "disclaimer",
    "dataset",
    "data_quality",
    "config_sha256",
    "config",
    "factor_definitions",
    "assumptions",
    "summary",
    "milestones",
    "performance",
    "costs_and_turnover",
    "exposure",
    "drawdown",
    "walk_forward",
    "sensitivity",
    "scenario_checks",
    "failure_scenarios",
}
SCENARIO_CHECK_IDS = [
    "restated_fundamental_not_used_before_release",
    "weights_sum_correctly_with_caps",
    "rank_invariant_to_valid_unit_rescaling",
    "costs_and_turnover_reconciled",
    "missing_values_handled_by_documented_policy",
]


def walk(node: Any) -> Any:
    """Every scalar in a nested JSON document."""
    if isinstance(node, dict):
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)
    else:
        yield node


def test_report_has_the_documented_top_level_shape(
    report: Dict[str, Any], context: Context
) -> None:
    assert set(report) == TOP_LEVEL_KEYS
    assert report["schema_version"] == REPORT_SCHEMA_VERSION
    assert report["contract_schema_version"] == CONTRACT_SCHEMA_VERSION
    assert report["engine_version"] == __version__
    assert report["trading_mode"] == "fixture"
    assert report["config_sha256"] == context.config.sha256()
    assert report["config"] == context.config.to_dict()
    assert report["report_id"].startswith("rpt_")
    assert report["dataset"]["synthetic"] is True
    assert report["dataset"]["dataset_id"] == context.provider.dataset_id


def test_report_states_what_it_is_not(report: Dict[str, Any]) -> None:
    assert report["disclaimer"] == DISCLAIMER
    for phrase in ("synthetic", "Simulated fills only", "Not investment advice"):
        assert phrase in report["disclaimer"]
    assert any("synthetic" in line for line in report["walk_forward"]["limitations"])


def test_report_is_strict_json_with_no_non_finite_numbers(report: Dict[str, Any]) -> None:
    text = json.dumps(report, sort_keys=True, allow_nan=False)
    assert json.loads(text) == report
    for value in walk(report):
        assert value is None or isinstance(value, (str, int, float, bool))
        if isinstance(value, float):
            assert math.isfinite(value)


def test_report_is_deterministic(
    report: Dict[str, Any], context: Context, runs: Dict[str, SimulationResult]
) -> None:
    again = build_report(context, runs, report["failure_scenarios"])
    assert json.dumps(again, sort_keys=True) == json.dumps(report, sort_keys=True)


def test_factor_definitions_are_exported_with_versions(report: Dict[str, Any]) -> None:
    definitions = report["factor_definitions"]
    assert [d["factor_id"] for d in definitions] == list(fd.FACTOR_IDS)
    assert {d["group"] for d in definitions} == set(fd.FACTOR_GROUPS)
    for definition in definitions:
        assert set(definition) == {
            "factor_id",
            "version",
            "group",
            "unit",
            "formula",
            "inputs",
            "availability",
            "missing_when",
        }
        assert definition["version"].count(".") == 2
        assert definition["formula"] and definition["availability"] and definition["inputs"]
        assert definition["missing_when"]  # every descriptor documents when it is missing


def test_assumptions_are_exported_with_a_status(report: Dict[str, Any]) -> None:
    records = report["assumptions"]
    assert [r["id"] for r in records] == [a.id for a in ASSUMPTIONS]
    assert len({r["id"] for r in records}) == len(records)
    for record in records:
        assert set(record) == {"id", "area", "status", "statement"}
        assert record["status"] in {DESIGN, FIXTURE, UNVERIFIED, NOT_PERFORMED}
        assert record["statement"].strip()
    # External facts that were not checked are labelled as such rather than asserted.
    assert any(r["status"] == UNVERIFIED for r in records)
    assert any(r["status"] == NOT_PERFORMED for r in records)


def test_every_milestone_names_its_baseline(report: Dict[str, Any]) -> None:
    milestones = report["milestones"]
    assert list(milestones) == sorted(milestones) and len(milestones) == 5
    assert [name.split("_")[0] for name in milestones] == ["M1", "M2", "M3", "M4", "M5"]
    for name, body in milestones.items():
        assert isinstance(body["baseline"], str) and body["baseline"], name


def test_scenario_checks_cover_the_five_plan_scenarios(report: Dict[str, Any]) -> None:
    checks = report["scenario_checks"]
    assert [c["id"] for c in checks] == SCENARIO_CHECK_IDS
    for check in checks:
        assert set(check) == {"id", "requirement", "passed", "evidence"}
        assert check["passed"] is True, check["id"]
        assert check["evidence"]
    assert report["summary"]["scenario_checks_passed"] == 5
    assert report["summary"]["scenario_checks_total"] == 5


def test_failure_scenarios_were_each_refused_with_the_expected_code(report: Dict[str, Any]) -> None:
    failures = report["failure_scenarios"]
    assert len(failures) == 5
    for failure in failures:
        assert failure["passed"] is True, failure["scenario"]
        assert failure["observed_code"] == failure["expected_code"]
    assert {f["expected_code"] for f in failures} == {
        "LOOKAHEAD_VIOLATION",
        "INFEASIBLE_CONSTRAINTS",
        "MISSING_CAPABILITY",
        "PERMISSION_DENIED",
        "INVALID_INPUT",
    }


def test_summary_and_performance_agree_with_the_simulation(
    report: Dict[str, Any], runs: Dict[str, SimulationResult]
) -> None:
    baseline, gross = runs[BASELINE], runs[GROSS]
    summary, performance = report["summary"], report["performance"]
    capital = baseline.initial_capital_paise
    final = baseline.nav["nav_paise"][-1]
    assert summary["rebalances"] == len(baseline.rebalances)
    assert summary["initial_capital_inr"] == f"{capital // 100}.{capital % 100:02d}"
    assert summary["final_nav_inr"] == f"{final // 100}.{final % 100:02d}"
    assert summary["period"]["start"] == baseline.first_execution_date.isoformat()
    assert summary["period"]["end"] == baseline.nav["trade_date"][-1].isoformat()

    net = performance["strategy_net_of_costs"]
    assert net["total_return"] == pytest.approx(final / capital - 1.0, rel=1e-12)
    assert summary["strategy_net_total_return"] == net["total_return"]
    gross_final = gross.nav["nav_paise"][-1]
    assert performance["strategy_gross_of_costs"]["total_return"] == pytest.approx(
        gross_final / capital - 1.0, rel=1e-12
    )
    assert gross_final > final
    assert set(performance) == {
        "strategy_net_of_costs",
        "strategy_gross_of_costs",
        "benchmark",
        "equal_weight_universe_gross",
        "relative_to_benchmark",
        "relative_to_equal_weight_universe",
    }
    assert performance["benchmark"]["benchmark_id"] == "SYNCAP_TR"
    assert summary["benchmark_total_return"] == performance["benchmark"]["total_return"]
    assert performance["relative_to_benchmark"]["active_total_return"] == pytest.approx(
        net["total_return"] - performance["benchmark"]["total_return"]
    )


def test_costs_block_reconciles_with_the_trade_ledger(
    report: Dict[str, Any], baseline: SimulationResult
) -> None:
    costs = report["costs_and_turnover"]
    assert list(costs["cost_by_component_paise"]) == sorted(COST_COMPONENTS)
    assert sum(costs["cost_by_component_paise"].values()) == costs["total_cost_paise"]
    assert costs["total_cost_paise"] == sum(r.total_cost_paise for r in baseline.rebalances)
    assert costs["trades"] == sum(len(r.trades) for r in baseline.rebalances)
    assert costs["traded_notional_paise"] == sum(
        r.buy_notional_paise + r.sell_notional_paise for r in baseline.rebalances
    )
    m4 = report["milestones"]["M4_rebalance_costs_benchmarks"]
    assert m4["costs"] == costs
    assert m4["final_nav_paise"]["net_of_costs"] == baseline.nav["nav_paise"][-1]


def test_walk_forward_and_sensitivity_cover_every_variant(
    report: Dict[str, Any], context: Context
) -> None:
    names = [BASELINE, *sorted(v.name for v in context.config.variants)]
    assert list(report["sensitivity"]) == sorted(names)
    assert GROSS not in report["sensitivity"]
    for name, row in report["sensitivity"].items():
        expected = {v.name: v.overrides for v in context.config.variants}.get(name, {})
        assert row["overrides"] == expected

    walk_forward = report["walk_forward"]
    cfg = context.config.walk_forward
    assert walk_forward["selection_metric"] == cfg.selection_metric
    assert len(walk_forward["folds"]) >= 2
    previous_test_end = date.min
    for fold in walk_forward["folds"]:
        train, test = fold["train_window"], fold["test_window"]
        assert train["start"] <= train["end"] < test["start"] <= test["end"]
        assert date.fromisoformat(test["start"]) > previous_test_end  # test windows are disjoint
        previous_test_end = date.fromisoformat(test["end"])
        assert set(fold["train"]) == set(fold["test"]) == set(names)
        assert fold["selected_variant"] in names
        assert 1 <= fold["selected_rank_in_test"] <= fold["variants_compared"] == len(names)
    assert set(walk_forward["stitched_out_of_sample_return"]) == {
        "selected",
        "baseline",
        "benchmark",
    }


def test_exposure_and_drawdown_are_reported_per_test_window(report: Dict[str, Any]) -> None:
    folds = [fold["fold"] for fold in report["walk_forward"]["folds"]]
    exposure, drawdown = report["exposure"], report["drawdown"]
    assert [w["fold"] for w in exposure["by_test_window"]] == folds
    assert [w["fold"] for w in drawdown["by_test_window"]] == folds
    assert set(exposure["full_period"]["active_factor_score"]) == set(fd.FACTOR_GROUPS)
    assert exposure["full_period"]["rebalances"] == report["summary"]["rebalances"]
    assert (
        sum(w["rebalances"] for w in exposure["by_test_window"])
        <= (exposure["full_period"]["rebalances"])
    )
    for window in drawdown["by_test_window"]:
        assert window["strategy_max_drawdown"] <= 0.0
    assert drawdown["strategy_net_of_costs"]["depth"] <= min(
        w["strategy_max_drawdown"] for w in drawdown["by_test_window"]
    )


def test_markdown_summary_carries_the_disclaimer_and_checks(report: Dict[str, Any]) -> None:
    text = render_markdown(report)
    assert text.startswith("# Factor engine report")
    assert DISCLAIMER in text
    assert text.count("| PASS |") == 5 and "FAIL" not in text
    assert report["report_id"] in text and report["config_sha256"] in text


def test_contract_objects_carry_a_schema_version(baseline: SimulationResult) -> None:
    signal = baseline.signals[0]
    documents = [
        signal.universe.to_dict(),
        signal.observations.records()[0].to_dict(),
        baseline.portfolios[0].to_dict(),
        baseline.rebalances[0].to_dict(),
        baseline.attributions[0].to_dict(),
    ]
    for document in documents:
        assert document["schema_version"] == CONTRACT_SCHEMA_VERSION
        json.dumps(document, allow_nan=False)  # serialisable as strict JSON
    assert signal.observations.schema_version == CONTRACT_SCHEMA_VERSION
    assert baseline.rebalances[0].to_dict()["execution_mode"] == "simulated"

    observation = signal.observations.records()[0].to_dict()
    assert {"value", "available_at", "as_of", "status", "missing_reason", "factor_version"} <= set(
        observation
    )
    assert observation["as_of"].endswith("Z")  # persisted timestamps are UTC


def test_stable_ids_are_unique_and_prefixed(baseline: SimulationResult) -> None:
    for prefix, ids in (
        ("pf_", [p.portfolio_id for p in baseline.portfolios]),
        ("rb_", [r.rebalance_id for r in baseline.rebalances]),
        ("attr_", [a.attribution_id for a in baseline.attributions]),
        ("uni_", [s.universe.snapshot_id for s in baseline.signals]),
    ):
        assert len(set(ids)) == len(ids), prefix
        assert all(i.startswith(prefix) for i in ids), prefix
    observation_ids = baseline.signals[0].observations.frame["observation_id"]
    assert observation_ids.n_unique() == observation_ids.len()


def test_exported_tables_have_stable_columns(context: Context, baseline: SimulationResult) -> None:
    nav = nav_table(context, baseline)
    assert nav.columns == [
        "trade_date",
        "nav_paise",
        "cash_paise",
        "positions",
        "stale_positions",
        "benchmark_level",
    ]
    weights = weights_table(baseline)
    assert weights.columns == [
        "signal_date",
        "execution_date",
        "portfolio_id",
        "instrument_id",
        "sector",
        "weight_ppm",
    ]
    invested = dict(weights.group_by("portfolio_id").agg(pl.col("weight_ppm").sum()).iter_rows())
    assert len(invested) == len(baseline.portfolios)
    for portfolio in baseline.portfolios:
        assert invested[portfolio.portfolio_id] + portfolio.cash_ppm == PPM

    trades = trades_table(baseline)
    assert [c for c in trades.columns if c.endswith("_paise")] == [
        "price_paise",
        "notional_paise",
        *[f"{c}_paise" for c in COST_COMPONENTS],
        "total_cost_paise",
    ]
    assert trades["total_cost_paise"].sum() == sum(r.total_cost_paise for r in baseline.rebalances)
    assert set(trades["side"].unique().to_list()) == {"BUY", "SELL"}

    attribution = attribution_table(baseline)
    assert attribution["price_pnl_paise"].sum() == sum(
        a.price_pnl_paise for a in baseline.attributions
    )
    observations = observations_table(baseline)
    assert observations.height == sum(s.observations.frame.height for s in baseline.signals)
    rankings = rankings_table(baseline)
    assert "signal_date" in rankings.columns
    assert rankings["signal_date"].n_unique() == len(baseline.signals)
