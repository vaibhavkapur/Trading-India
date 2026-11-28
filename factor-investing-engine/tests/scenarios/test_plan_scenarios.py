"""The five scenarios the plan requires, asserted directly on the committed fixture run.

Each test recomputes its evidence from the simulation's own records (observations, weights,
trades, NAV) instead of trusting the pass/fail flags in the report; the last test then checks
that the report's flags agree.
"""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import polars as pl
import pytest

from conftest import FIXTURES_DIR
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import SIDE_BUY, STATUS_MISSING, STATUS_OK
from factor_engine.domain.money import PPM
from factor_engine.domain.timeutil import UTC
from factor_engine.services import evidence
from factor_engine.services.pipeline import Context
from factor_engine.services.ranking import (
    REASON_INSUFFICIENT_COVERAGE,
    rank_universe,
)
from factor_engine.services.simulation import SimulationResult

MARCH_2021 = date(2021, 3, 31)
SPECIAL_CASES: Dict[str, Any] = json.loads(
    (FIXTURES_DIR / "manifest.json").read_text(encoding="utf-8")
)["special_cases"]
RESTATED = SPECIAL_CASES["restated_march_2021_released_2021_09_20"]
LATE = SPECIAL_CASES["march_2021_released_after_close_on"]["instrument_id"]
NO_FUNDAMENTALS = SPECIAL_CASES["no_fundamentals"]


def signal_on(result: SimulationResult, day: date) -> Any:
    return next(s for s in result.signals if s.signal_date == day)


def value_of(signal: Any, instrument: str, factor_id: str) -> Optional[float]:
    row = signal.observations.frame.filter(
        (pl.col("instrument_id") == instrument) & (pl.col("factor_id") == factor_id)
    ).row(0, named=True)
    return None if row["status"] == STATUS_MISSING else float(row["value"])


# --- 1. restated fundamental not used before release -------------------------------------------


def test_restated_quarter_is_used_only_from_its_release(
    context: Context, baseline: SimulationResult
) -> None:
    lag = context.config.lags.fundamentals_fallback_lag_days
    rows = context.provider.fundamentals_latest_unsafe(date(2021, 12, 31)).filter(
        (pl.col("instrument_id") == RESTATED) & (pl.col("fiscal_period_end") == MARCH_2021)
    )
    assert rows["revision"].item() == 1  # the final figures are the restated ones

    seen: Dict[date, int] = {}
    profit: Dict[date, int] = {}
    for signal in baseline.signals:
        known = context.provider.fundamentals_as_of(signal.decision_time, lag).filter(
            (pl.col("instrument_id") == RESTATED) & (pl.col("fiscal_period_end") == MARCH_2021)
        )
        if known.height:
            seen[signal.signal_date] = known["revision"].item()
            profit[signal.signal_date] = known["net_profit_paise"].item()

    before = {d: r for d, r in seen.items() if d < date(2021, 9, 20)}
    after = {d: r for d, r in seen.items() if d >= date(2021, 9, 20)}
    assert before and set(before.values()) == {0}  # e.g. the June, July and August 2021 signals
    assert after and set(after.values()) == {1}
    assert date(2021, 8, 31) in before and date(2021, 9, 30) in after
    assert profit[date(2021, 8, 31)] != profit[date(2021, 9, 30)]

    # The restatement moves the earnings yield at the first signal after its release, by
    # more than the month's price change alone could.
    august = value_of(signal_on(baseline, date(2021, 8, 31)), RESTATED, "earnings_yield")
    september = value_of(signal_on(baseline, date(2021, 9, 30)), RESTATED, "earnings_yield")
    assert august is not None and september is not None
    assert abs(september / august - 1.0) > 0.05


def test_a_result_released_after_the_close_waits_for_the_next_signal(
    context: Context, baseline: SimulationResult
) -> None:
    """Released at 16:00 IST on the June-2021 month-end: thirty minutes after the decision."""
    lag = context.config.lags.fundamentals_fallback_lag_days
    june, july = signal_on(baseline, date(2021, 6, 30)), signal_on(baseline, date(2021, 7, 30))
    assert june.decision_time == datetime(2021, 6, 30, 10, 0, tzinfo=UTC)

    def latest_period(signal: Any) -> date:
        frame = context.provider.fundamentals_as_of(signal.decision_time, lag)
        periods: List[date] = frame.filter(pl.col("instrument_id") == LATE)[
            "fiscal_period_end"
        ].to_list()
        return max(periods)

    assert latest_period(june) < MARCH_2021
    assert latest_period(july) >= MARCH_2021


def test_no_observation_anywhere_was_available_after_its_decision_time(
    baseline: SimulationResult,
) -> None:
    checked = 0
    for signal in baseline.signals:
        ok = signal.observations.frame.filter(pl.col("status") == STATUS_OK)
        checked += ok.height
        assert ok.filter(pl.col("available_at_utc").is_null()).height == 0
        assert ok.filter(pl.col("available_at_utc") > pl.col("as_of_utc")).height == 0
        assert signal.observations.frame["as_of_utc"].n_unique() == 1
    assert checked > 20_000  # 60 signal dates x roughly 80 instruments x 7 descriptors


# --- 2. weights sum correctly with caps --------------------------------------------------------


def test_every_portfolio_sums_to_one_and_respects_its_caps(baseline: SimulationResult) -> None:
    cfg = baseline.config.portfolio
    at_name_cap = at_sector_cap = 0
    for portfolio in baseline.portfolios:
        weights = portfolio.weights_ppm
        assert all(isinstance(w, int) and w > 0 for w in weights.values())  # long-only
        assert portfolio.cash_ppm >= 0
        assert sum(weights.values()) + portfolio.cash_ppm == PPM  # exactly, not approximately
        for instrument, weight in weights.items():
            if instrument not in portfolio.cap_exempt_instruments:
                assert weight <= cfg.name_cap_ppm
        for sector, weight in portfolio.sector_weights_ppm().items():
            if sector not in portfolio.cap_exempt_sectors:
                assert weight <= cfg.sector_cap_ppm
        at_name_cap += max(weights.values()) == cfg.name_cap_ppm
        at_sector_cap += max(portfolio.sector_weights_ppm().values()) >= cfg.sector_cap_ppm - 50
    # The caps are not vacuous on this dataset: both bind on real rebalances.
    assert at_name_cap >= 30
    assert at_sector_cap >= 5
    assert len(baseline.portfolios) == 60


def test_planned_turnover_respects_the_cap_unless_a_hard_cap_needed_curing(
    baseline: SimulationResult,
) -> None:
    cap = baseline.config.portfolio.turnover_cap_ppm / PPM
    binding = 0
    for portfolio in baseline.portfolios[1:]:  # the first is funded from cash and is exempt
        d = portfolio.diagnostics
        if d["turnover_cap_relaxed"]:
            assert d["cap_cure_applied"]
        else:
            assert d["planned_turnover"] <= cap + 1e-12
        binding += bool(d["turnover_cap_binding"])
    assert binding >= 10


# --- 3. rank invariant to valid unit rescaling -------------------------------------------------


def test_ranks_do_not_change_under_valid_unit_rescaling(
    context: Context, baseline: SimulationResult
) -> None:
    cfg = context.config
    for signal in baseline.signals[::6]:  # ten dates spread over the five years
        rescaled = evidence.rescale_units(signal.observations)
        # The rescaling really changes the stored numbers (ratios x100, cap in crore)...
        original_values = signal.observations.frame["value"].drop_nulls()
        assert not rescaled.frame["value"].drop_nulls().equals(original_values)
        # ...and leaves every rank where it was.
        ranking = rank_universe(rescaled, signal.universe, cfg.ranking, cfg.factors)
        assert ranking.frame.select("instrument_id", "rank").equals(
            signal.ranking.frame.select("instrument_id", "rank")
        )
        assert ranking.ranked_ids() == signal.ranking.ranked_ids()


def test_rescaling_one_descriptor_alone_does_not_move_ranks(
    context: Context, baseline: SimulationResult
) -> None:
    cfg = context.config
    signal = signal_on(baseline, cfg.report.demo_date)
    for factor_id, scale, shift in (
        ("earnings_yield", 10_000.0, 0.0),  # basis points
        ("momentum_12_1", 100.0, 0.0),  # percent
        ("low_volatility", 1.0 / math.sqrt(252), 0.0),  # daily instead of annualised
        ("small_size", 1.0, -math.log(100.0)),  # market cap in paise instead of rupees
    ):
        frame = signal.observations.frame.with_columns(
            pl.when(pl.col("factor_id") == factor_id)
            .then(pl.col("value") * scale + shift)
            .otherwise(pl.col("value"))
            .alias("value")
        )
        changed = type(signal.observations)(
            as_of=signal.observations.as_of, dataset_id=signal.observations.dataset_id, frame=frame
        ).validate()
        ranking = rank_universe(changed, signal.universe, cfg.ranking, cfg.factors)
        assert ranking.ranked_ids() == signal.ranking.ranked_ids(), factor_id


# --- 4. costs and turnover reconciled ----------------------------------------------------------


def test_costs_and_turnover_reconcile_to_the_paisa(baseline: SimulationResult) -> None:
    total_cost = traded = 0
    for rebalance in baseline.rebalances:
        buys = sum(t.notional_paise for t in rebalance.trades if t.side == SIDE_BUY)
        sells = sum(t.notional_paise for t in rebalance.trades if t.side != SIDE_BUY)
        cost = sum(sum(t.costs_paise.values()) for t in rebalance.trades)
        assert all(t.notional_paise == t.quantity * t.price_paise for t in rebalance.trades)
        assert rebalance.cash_post_paise == rebalance.cash_pre_paise + sells - buys - cost
        assert rebalance.cash_post_paise >= 0  # never borrows
        assert rebalance.nav_post_paise == rebalance.nav_pre_paise - cost
        assert rebalance.turnover_ppm == (buys + sells) * PPM // (2 * rebalance.nav_pre_paise)
        total_cost += cost
        traded += buys + sells

    price_pnl = sum(sum(a.pnl_by_instrument_paise.values()) for a in baseline.attributions)
    final_nav = baseline.nav["nav_paise"][-1]
    assert baseline.initial_capital_paise + price_pnl - total_cost == final_nav
    assert all(a.residual_paise == 0 for a in baseline.attributions)
    assert total_cost > 0 and 10 < total_cost / traded * 1e4 < 40  # roughly 24-25 bps a side


def test_costs_scale_with_the_cost_multiplier(runs: Dict[str, SimulationResult]) -> None:
    gross, net, doubled = runs["gross_of_costs"], runs["baseline"], runs["costs_doubled"]
    assert all(r.total_cost_paise == 0 for r in gross.rebalances)
    final = {name: run.nav["nav_paise"][-1] for name, run in runs.items()}
    assert final["gross_of_costs"] > final["baseline"] > final["costs_doubled"]
    net_cost = sum(r.total_cost_paise for r in net.rebalances)
    doubled_cost = sum(r.total_cost_paise for r in doubled.rebalances)
    assert 1.8 < doubled_cost / net_cost < 2.1  # GST is not doubled twice; paths differ slightly


def test_realised_turnover_tracks_the_plan(baseline: SimulationResult) -> None:
    """Fills happen one session after the decision, in whole shares, so realised turnover
    differs from the plan by a small amount, not by a different order of magnitude."""
    gaps = [
        abs(rebalance.turnover_ppm / PPM - portfolio.diagnostics["planned_turnover"])
        for portfolio, rebalance in zip(baseline.portfolios, baseline.rebalances)
    ]
    assert max(gaps) < 0.02
    assert sum(gaps) / len(gaps) < 0.005


# --- 5. missing values handled by documented policy --------------------------------------------


def test_missing_observations_keep_a_reason_and_no_value(baseline: SimulationResult) -> None:
    reasons = set()
    for signal in baseline.signals:
        frame = signal.observations.frame
        missing = frame.filter(pl.col("status") == STATUS_MISSING)
        assert missing.filter(pl.col("value").is_not_null()).height == 0  # never coerced to 0
        assert missing.filter(pl.col("missing_reason").is_null()).height == 0
        assert missing.filter(pl.col("available_at_utc").is_not_null()).height == 0
        ok = frame.filter(pl.col("status") == STATUS_OK)
        assert ok.filter(pl.col("value").is_null() | ~pl.col("value").is_finite()).height == 0
        assert ok.filter(pl.col("missing_reason").is_not_null()).height == 0
        reasons |= set(missing["missing_reason"].unique().to_list())
    documented = {reason for d in fd.DEFINITIONS for reason in d.missing_when}
    assert reasons <= documented
    # The fixture exercises most of the documented reasons.
    assert {
        fd.REASON_NO_FUNDAMENTALS,
        fd.REASON_INCOMPLETE_TTM,
        fd.REASON_NULL_INPUT,
        fd.REASON_NON_POSITIVE_BOOK,
        fd.REASON_INSUFFICIENT_HISTORY,
        fd.REASON_NO_PRICE,
    } <= reasons


def test_instrument_without_fundamentals_is_unranked_and_never_held(
    baseline: SimulationResult,
) -> None:
    eligible_dates = 0
    for signal, portfolio in zip(baseline.signals, baseline.portfolios):
        assert NO_FUNDAMENTALS not in portfolio.weights_ppm
        if NO_FUNDAMENTALS not in signal.universe.members:
            continue
        eligible_dates += 1
        row = signal.ranking.frame.filter(pl.col("instrument_id") == NO_FUNDAMENTALS).row(
            0, named=True
        )
        # Only momentum and volatility are observable: two groups, below the minimum of three.
        assert row["rank"] is None and row["composite"] is None
        assert row["unranked_reason"] == REASON_INSUFFICIENT_COVERAGE
        assert row["factors_present"] == 2
    assert eligible_dates > 50


def test_imputed_groups_are_flagged_and_ranked_names_meet_the_coverage_minimum(
    baseline: SimulationResult,
) -> None:
    minimum = baseline.config.ranking.min_factors_present
    imputed_dates = 0
    for signal in baseline.signals:
        frame = signal.ranking.frame
        ranked = frame.filter(pl.col("rank").is_not_null())
        assert ranked.filter(pl.col("factors_present") < minimum).height == 0
        assert ranked["rank"].sort().to_list() == list(range(1, ranked.height + 1))
        partial = ranked.filter(pl.col("factors_present") < len(fd.FACTOR_GROUPS))
        assert partial.filter(pl.col("imputed_groups") == "").height == 0  # always flagged
        imputed_dates += partial.height
        assert signal.ranking.diagnostics["ranked_with_imputed_group"] == partial.height
    assert imputed_dates > 0


def test_only_ranked_instruments_enter_a_portfolio(baseline: SimulationResult) -> None:
    held: set = set()
    for signal, portfolio in zip(baseline.signals, baseline.portfolios):
        ranked = set(signal.ranking.ranked_ids())
        entrants = set(portfolio.weights_ppm) - held
        assert entrants <= ranked
        assert entrants <= set(signal.universe.members)
        held = set(portfolio.weights_ppm)


# --- the report agrees -------------------------------------------------------------------------


def test_report_scenario_checks_all_pass_with_non_trivial_evidence(report: Dict[str, Any]) -> None:
    checks = {c["id"]: c for c in report["scenario_checks"]}
    assert all(c["passed"] for c in checks.values())
    restated = checks["restated_fundamental_not_used_before_release"]["evidence"]
    assert restated["observations_available_after_decision_time"] == 0
    assert restated["fundamental_rows_used_before_release"] == 0
    assert restated["restatement_instances_withheld_until_release"] > 0
    weights = checks["weights_sum_correctly_with_caps"]["evidence"]
    assert weights["summing_to_exactly_1000000_ppm"] == weights["portfolios"] == 60
    assert weights["with_a_cap_breach"] == 0
    assert (
        checks["rank_invariant_to_valid_unit_rescaling"]["evidence"][
            "instruments_whose_rank_changed"
        ]
        == 0
    )
    reconciled = checks["costs_and_turnover_reconciled"]["evidence"]
    assert reconciled["unexplained_paise"] == 0 and reconciled["rebalance_ledger_breaks"] == 0
    missing = checks["missing_values_handled_by_documented_policy"]["evidence"]
    assert missing["missing_observations_carrying_a_value"] == 0
    assert missing["unranked_instruments_entering_a_portfolio"] == 0
    assert missing["unranked_instrument_dates"] > 0


@pytest.mark.parametrize("check", [evidence.check_weights, evidence.check_reconciliation])
def test_checks_fail_when_the_evidence_is_broken(baseline: SimulationResult, check: Any) -> None:
    """The checks are not tautologies: corrupt one record and the check must fail."""
    portfolio = baseline.portfolios[5]
    heaviest = max(portfolio.weights_ppm, key=lambda i: portfolio.weights_ppm[i])
    broken_portfolio = dataclasses.replace(
        portfolio,
        weights_ppm={**portfolio.weights_ppm, heaviest: portfolio.weights_ppm[heaviest] + 1},
    )
    rebalance = baseline.rebalances[5]
    broken_rebalance = dataclasses.replace(rebalance, cash_post_paise=rebalance.cash_post_paise + 1)
    broken = dataclasses.replace(
        baseline,
        portfolios=(*baseline.portfolios[:5], broken_portfolio, *baseline.portfolios[6:]),
        rebalances=(*baseline.rebalances[:5], broken_rebalance, *baseline.rebalances[6:]),
    )
    assert check(baseline)["passed"] is True
    assert check(broken)["passed"] is False
