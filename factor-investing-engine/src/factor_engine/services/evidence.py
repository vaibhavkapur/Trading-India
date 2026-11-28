"""Milestone demonstrations and scenario checks computed from an actual run.

Each milestone section compares the stage against the preceding milestone as its baseline.
Each scenario check restates one acceptance criterion from ``plan.md`` and reports whether
it held on this run, with the numbers behind the verdict. These complement the test suite:
tests prove the rules on small hand-made cases; these show them holding on the full fixture.
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import polars as pl

from factor_engine.config import PortfolioConfig, RankingConfig
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import (
    STATUS_MISSING,
    STATUS_OK,
    FactorObservationSet,
    PortfolioWeights,
)
from factor_engine.domain.money import PPM
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.factors import compute_observations
from factor_engine.services.pipeline import GROSS, Context
from factor_engine.services.portfolio import construct_portfolio
from factor_engine.services.ranking import RankingResult, rank_universe
from factor_engine.services.signals import Signal
from factor_engine.services.simulation import SimulationResult
from factor_engine.services.walkforward import BASELINE

# Unit changes applied in the rescaling check: ratios as percentages, annualised volatility
# as a percentage, and market cap in crore rupees instead of rupees (which shifts -ln(cap)).
PERCENT = 100.0
LN_CRORE = math.log(1e7)


def demo_index(result: SimulationResult, demo_date: date) -> int:
    """Position of the configured demonstration date among the run's signal dates."""
    for index, signal in enumerate(result.signals):
        if signal.signal_date == demo_date:
            return index
    raise EngineError(
        ErrorCode.CONFIG_INVALID,
        "report.demo_signal_date is not a rebalance signal date in this run",
        {
            "demo_signal_date": demo_date.isoformat(),
            "first_signal_date": result.signals[0].signal_date.isoformat(),
            "last_signal_date": result.signals[-1].signal_date.isoformat(),
        },
    )


def _values(observations: FactorObservationSet, factor_id: str) -> Dict[str, Optional[float]]:
    rows = observations.frame.filter(pl.col("factor_id") == factor_id)
    return dict(zip(rows["instrument_id"].to_list(), rows["value"].to_list()))


def _top(ranking: RankingResult, n: int) -> List[str]:
    return ranking.ranked_ids()[:n]


def _sector_counts(ranking: RankingResult, ids: List[str]) -> Dict[str, int]:
    sector = dict(zip(ranking.frame["instrument_id"].to_list(), ranking.frame["sector"].to_list()))
    counts: Dict[str, int] = {}
    for instrument in ids:
        counts[sector[instrument]] = counts.get(sector[instrument], 0) + 1
    return dict(sorted(counts.items()))


def _spearman(a: RankingResult, b: RankingResult) -> Optional[float]:
    rank_a = dict(zip(a.frame["instrument_id"].to_list(), a.frame["rank"].to_list()))
    rank_b = dict(zip(b.frame["instrument_id"].to_list(), b.frame["rank"].to_list()))
    common = sorted(i for i in rank_a if rank_a[i] is not None and rank_b.get(i) is not None)
    if len(common) < 3:
        return None
    x = np.array([rank_a[i] for i in common], dtype=float)
    y = np.array([rank_b[i] for i in common], dtype=float)
    return float(np.corrcoef(x, y)[0, 1])


def _portfolio_shape(portfolio: PortfolioWeights) -> Dict[str, Any]:
    sector_weights = portfolio.sector_weights_ppm()
    return {
        "names": len(portfolio.weights_ppm),
        "max_name_weight_ppm": max(portfolio.weights_ppm.values()),
        "max_sector_weight_ppm": max(sector_weights.values()),
        "sector_weights_ppm": sector_weights,
        "cash_ppm": portfolio.cash_ppm,
        "total_ppm": sum(portfolio.weights_ppm.values()) + portfolio.cash_ppm,
        "planned_turnover": portfolio.diagnostics["planned_turnover"],
    }


# --- milestone demonstrations ---------------------------------------------------------------------


def m1_factors_and_eligibility(context: Context, signal: Signal) -> Dict[str, Any]:
    """M1: point-in-time observations versus a naive 'latest figures' baseline."""
    cfg = context.config
    frame = signal.observations.frame
    coverage: Dict[str, Any] = {}
    for factor_id in fd.FACTOR_IDS:
        rows = frame.filter(pl.col("factor_id") == factor_id)
        reasons = (
            rows.filter(pl.col("status") == STATUS_MISSING)
            .group_by("missing_reason")
            .len()
            .sort("missing_reason")
        )
        coverage[factor_id] = {
            "ok": rows.filter(pl.col("status") == STATUS_OK).height,
            "missing_by_reason": dict(
                zip(reasons["missing_reason"].to_list(), reasons["len"].to_list())
            ),
        }
    exclusion_counts: Dict[str, int] = {}
    for reasons_for in signal.universe.exclusions.values():
        for reason in reasons_for:
            exclusion_counts[reason] = exclusion_counts.get(reason, 0) + 1

    naive = compute_observations(
        as_of_date=signal.signal_date,
        decision_time=signal.decision_time,
        prices=context.prices,
        fundamentals=context.provider.fundamentals_latest_unsafe(signal.signal_date),
        dataset_id=context.provider.dataset_id,
        lags=cfg.lags,
        factors=cfg.factors,
        source="lookahead-baseline",
    ).observations
    pit_ey, naive_ey = (
        _values(signal.observations, "earnings_yield"),
        _values(naive, "earnings_yield"),
    )
    differing = sorted(i for i in pit_ey if pit_ey[i] != naive_ey[i])
    examples = sorted(
        differing,
        key=lambda i: -abs((pit_ey[i] or 0.0) - (naive_ey[i] or 0.0)),
    )[:5]
    return {
        "signal_date": signal.signal_date.isoformat(),
        "decision_time": signal.observations.as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "baseline": "naive: final reported figures for every fiscal period that had ended, "
        "ignoring when they were released (look-ahead biased)",
        "universe": {
            "instruments": len(context.prices.instruments),
            "eligible": len(signal.universe.members),
            "excluded_by_reason": dict(sorted(exclusion_counts.items())),
        },
        "observation_coverage": coverage,
        "fundamentals_withheld_by_point_in_time_rule": context.provider.pit_coverage(
            signal.decision_time, cfg.lags.fundamentals_fallback_lag_days
        ),
        "earnings_yield_vs_baseline": {
            "instruments_with_a_different_value": len(differing),
            "largest_differences": [
                {"instrument_id": i, "point_in_time": pit_ey[i], "lookahead_baseline": naive_ey[i]}
                for i in examples
            ],
        },
    }


def m2_ranking(context: Context, signal: Signal) -> Dict[str, Any]:
    """M2: winsorised, sector-aware ranking versus raw universe-wide ranking."""
    cfg = context.config
    baseline = rank_universe(
        signal.observations,
        signal.universe,
        RankingConfig(
            winsor_lower_quantile=0.0,
            winsor_upper_quantile=1.0,
            neutralization="universe",
            min_sector_size=cfg.ranking.min_sector_size,
            min_factors_present=cfg.ranking.min_factors_present,
        ),
        cfg.factors,
    )
    n = cfg.portfolio.top_n
    top_now, top_before = _top(signal.ranking, n), _top(baseline, n)

    def max_abs_z(ranking: RankingResult) -> Dict[str, Optional[float]]:
        out: Dict[str, Optional[float]] = {}
        for factor_id in fd.FACTOR_IDS:
            value = ranking.frame[f"z__{factor_id}"].abs().max()
            out[factor_id] = None if value is None else float(value)  # type: ignore[arg-type]
        return out

    diagnostics = signal.ranking.diagnostics
    return {
        "signal_date": signal.signal_date.isoformat(),
        "baseline": "M1 observations ranked with no winsorisation and universe-wide z-scores",
        "top_n": n,
        "top_n_overlap": len(set(top_now) & set(top_before)),
        "rank_correlation_with_baseline": _spearman(signal.ranking, baseline),
        "top_n_sector_counts": {
            "baseline": _sector_counts(baseline, top_before),
            "this_milestone": _sector_counts(signal.ranking, top_now),
        },
        "max_abs_z_score": {
            "baseline": max_abs_z(baseline),
            "this_milestone": max_abs_z(signal.ranking),
        },
        "missing_value_policy": {
            "min_factors_present": cfg.ranking.min_factors_present,
            "ranked": diagnostics["ranked"],
            "ranked_with_an_imputed_group": diagnostics["ranked_with_imputed_group"],
            "imputed_by_group": diagnostics["imputed_by_group"],
            "unranked_insufficient_coverage": diagnostics["unranked"],
        },
    }


def m3_portfolio(context: Context, result: SimulationResult, index: int) -> Dict[str, Any]:
    """M3: capped, turnover-controlled weights versus an unconstrained top-N of the same ranks."""
    cfg = context.config
    signal, prior, constrained = (
        result.signals[index],
        result.priors[index],
        result.portfolios[index],
    )
    unconstrained = construct_portfolio(
        ranking=signal.ranking,
        universe=signal.universe,
        prior=prior,
        cfg=PortfolioConfig(
            top_n=cfg.portfolio.top_n,
            buffer_rank=cfg.portfolio.top_n,
            weighting=cfg.portfolio.weighting,
            name_cap="1",
            sector_cap="1",
            turnover_cap="1",
        ),
        as_of=signal.decision_time,
    )
    diagnostics = [p.diagnostics for p in result.portfolios]
    later = diagnostics[1:]  # the initial funding is exempt from the turnover cap
    return {
        "signal_date": signal.signal_date.isoformat(),
        "baseline": "M2 ranks as a top-N rank-weighted portfolio with no name cap, no sector "
        "cap, no retention buffer and no turnover cap",
        "constraints": {
            "name_cap_ppm": cfg.portfolio.name_cap_ppm,
            "sector_cap_ppm": cfg.portfolio.sector_cap_ppm,
            "turnover_cap_ppm": cfg.portfolio.turnover_cap_ppm,
        },
        "baseline_portfolio": _portfolio_shape(unconstrained),
        "this_milestone_portfolio": _portfolio_shape(constrained),
        "names_at_cap_in_target": constrained.diagnostics["names_at_cap"],
        "sectors_at_cap_in_target": constrained.diagnostics["sectors_at_cap"],
        "across_all_rebalances": {
            "rebalances": len(diagnostics),
            "with_a_name_at_cap": sum(1 for d in diagnostics if d["names_at_cap"]),
            "with_a_sector_at_cap": sum(1 for d in diagnostics if d["sectors_at_cap"]),
            "cap_cure_applied": sum(1 for d in diagnostics if d["cap_cure_applied"]),
            "turnover_cap_binding": sum(1 for d in later if d["turnover_cap_binding"]),
            "turnover_cap_relaxed_for_hard_caps": sum(
                1 for d in later if d["turnover_cap_relaxed"]
            ),
            "max_planned_turnover_after_funding": max(
                (d["planned_turnover"] for d in later), default=None
            ),
            "max_unconstrained_turnover_after_funding": max(
                (d["target_turnover"] for d in later), default=None
            ),
        },
    }


def cost_totals(result: SimulationResult) -> Dict[str, Any]:
    components: Dict[str, int] = {}
    traded = 0
    for rebalance in result.rebalances:
        traded += rebalance.buy_notional_paise + rebalance.sell_notional_paise
        for name, amount in rebalance.costs_paise.items():
            components[name] = components.get(name, 0) + amount
    total = sum(components.values())
    later = result.rebalances[1:]
    return {
        "rebalances": len(result.rebalances),
        "trades": sum(len(r.trades) for r in result.rebalances),
        "traded_notional_paise": traded,
        "total_cost_paise": total,
        "cost_by_component_paise": dict(sorted(components.items())),
        "cost_bps_of_traded_notional": total / traded * 1e4 if traded else None,
        "mean_one_way_turnover_after_funding": (
            sum(r.turnover_ppm for r in later) / len(later) / PPM if later else None
        ),
        "trades_skipped_no_price": sum(len(r.skipped) for r in result.rebalances),
    }


def m4_costs(runs: Mapping[str, SimulationResult]) -> Dict[str, Any]:
    """M4: the same strategy net of costs versus gross of costs."""
    net, gross = runs[BASELINE], runs[GROSS]
    net_final, gross_final = net.nav["nav_paise"][-1], gross.nav["nav_paise"][-1]
    capital = net.initial_capital_paise
    return {
        "baseline": "M3 portfolios simulated with every cost rate multiplied by zero",
        "initial_capital_paise": capital,
        "final_nav_paise": {"gross_of_costs": gross_final, "net_of_costs": net_final},
        "total_return": {
            "gross_of_costs": gross_final / capital - 1.0,
            "net_of_costs": net_final / capital - 1.0,
        },
        "return_given_up_to_costs": (gross_final - net_final) / capital,
        "costs": cost_totals(net),
    }


# --- scenario checks ---------------------------------------------------------------------------


def _check(
    check_id: str, requirement: str, passed: bool, evidence: Dict[str, Any]
) -> Dict[str, Any]:
    return {
        "id": check_id,
        "requirement": requirement,
        "passed": bool(passed),
        "evidence": evidence,
    }


def check_restatements(context: Context, result: SimulationResult) -> Dict[str, Any]:
    lag = context.config.lags.fundamentals_fallback_lag_days
    observations_checked = late = withheld = leaked = 0
    example: Optional[Dict[str, Any]] = None
    key = ["instrument_id", "fiscal_period_end"]
    for signal in result.signals:
        frame = signal.observations.frame.filter(pl.col("status") == STATUS_OK)
        observations_checked += frame.height
        late += frame.filter(pl.col("available_at_utc") > pl.col("as_of_utc")).height

        known = context.provider.fundamentals_as_of(signal.decision_time, lag)
        decision_naive = signal.observations.frame["as_of_utc"][0]
        leaked += known.filter(pl.col("available_at_utc") > decision_naive).height
        final = context.provider.fundamentals_latest_unsafe(signal.signal_date)
        pending = known.join(final, on=key, suffix="_final").filter(
            pl.col("revision_final") > pl.col("revision")
        )
        withheld += pending.height
        if example is None and pending.height:
            row = pending.sort(key).row(0, named=True)
            example = {
                "signal_date": signal.signal_date.isoformat(),
                "instrument_id": row["instrument_id"],
                "fiscal_period_end": row["fiscal_period_end"].isoformat(),
                "revision_used": row["revision"],
                "net_profit_paise_used": row["net_profit_paise"],
                "later_revision_not_used": row["revision_final"],
                "net_profit_paise_later_restated_to": row["net_profit_paise_final"],
            }
    return _check(
        "restated_fundamental_not_used_before_release",
        "A restated fundamental is not used before its release time.",
        late == 0 and leaked == 0 and withheld > 0,
        {
            "signal_dates": len(result.signals),
            "observations_checked": observations_checked,
            "observations_available_after_decision_time": late,
            "fundamental_rows_used_before_release": leaked,
            "restatement_instances_withheld_until_release": withheld,
            "example": example,
        },
    )


def check_weights(result: SimulationResult) -> Dict[str, Any]:
    exact = breaches = at_name_cap = 0
    max_name = max_sector = 0
    for portfolio in result.portfolios:
        exact += sum(portfolio.weights_ppm.values()) + portfolio.cash_ppm == PPM
        sector_weights = portfolio.sector_weights_ppm()
        name_ok = all(
            w <= portfolio.name_cap_ppm or i in portfolio.cap_exempt_instruments
            for i, w in portfolio.weights_ppm.items()
        )
        sector_ok = all(
            w <= portfolio.sector_cap_ppm or s in portfolio.cap_exempt_sectors
            for s, w in sector_weights.items()
        )
        breaches += not (name_ok and sector_ok)
        at_name_cap += any(w == portfolio.name_cap_ppm for w in portfolio.weights_ppm.values())
        max_name = max(max_name, *portfolio.weights_ppm.values())
        max_sector = max(max_sector, *sector_weights.values())
    count = len(result.portfolios)
    return _check(
        "weights_sum_correctly_with_caps",
        "Long-only weights plus cash sum to exactly 100% and respect name and sector caps.",
        exact == count and breaches == 0,
        {
            "portfolios": count,
            "summing_to_exactly_1000000_ppm": exact,
            "with_a_cap_breach": breaches,
            "with_a_holding_exactly_at_the_name_cap": at_name_cap,
            "name_cap_ppm": result.config.portfolio.name_cap_ppm,
            "largest_name_weight_ppm": max_name,
            "sector_cap_ppm": result.config.portfolio.sector_cap_ppm,
            "largest_sector_weight_ppm": max_sector,
            "cap_exempt_frozen_holdings": sum(
                len(p.cap_exempt_instruments) for p in result.portfolios
            ),
        },
    )


def rescale_units(observations: FactorObservationSet) -> FactorObservationSet:
    """The same observations expressed in different, equally valid units."""
    scaled = observations.frame.with_columns(
        pl.when(pl.col("factor_id") == "small_size")
        .then(pl.col("value") + LN_CRORE)
        .otherwise(pl.col("value") * PERCENT)
        .alias("value")
    )
    return FactorObservationSet(
        as_of=observations.as_of, dataset_id=observations.dataset_id, frame=scaled
    ).validate()


def check_rescaling(context: Context, signal: Signal) -> Dict[str, Any]:
    cfg = context.config
    rescaled = rank_universe(
        rescale_units(signal.observations), signal.universe, cfg.ranking, cfg.factors
    )
    original = dict(
        zip(signal.ranking.frame["instrument_id"].to_list(), signal.ranking.frame["rank"].to_list())
    )
    changed = dict(zip(rescaled.frame["instrument_id"].to_list(), rescaled.frame["rank"].to_list()))
    moved = sorted(i for i in original if original[i] != changed[i])
    return _check(
        "rank_invariant_to_valid_unit_rescaling",
        "Ranks do not change when descriptors are expressed in different valid units.",
        not moved,
        {
            "signal_date": signal.signal_date.isoformat(),
            "rescaling": "ratios and volatility as percentages (x100); market cap in crore "
            "rupees, shifting -ln(cap) by ln(1e7)",
            "instruments_ranked": sum(1 for r in original.values() if r is not None),
            "instruments_whose_rank_changed": len(moved),
        },
    )


def check_reconciliation(result: SimulationResult) -> Dict[str, Any]:
    costs = cost_totals(result)
    price_pnl = sum(a.price_pnl_paise for a in result.attributions)
    final_nav = result.nav["nav_paise"][-1]
    residual = result.initial_capital_paise + price_pnl - costs["total_cost_paise"] - final_nav
    ledger_breaks = 0
    for rebalance in result.rebalances:
        expected_cash = (
            rebalance.cash_pre_paise
            + rebalance.sell_notional_paise
            - rebalance.buy_notional_paise
            - rebalance.total_cost_paise
        )
        ledger_breaks += expected_cash != rebalance.cash_post_paise
        ledger_breaks += rebalance.nav_pre_paise - rebalance.total_cost_paise != (
            rebalance.nav_post_paise
        )
        ledger_breaks += rebalance.turnover_ppm != (
            (rebalance.buy_notional_paise + rebalance.sell_notional_paise)
            * PPM
            // (2 * rebalance.nav_pre_paise)
        )
    attribution_residual = sum(abs(a.residual_paise) for a in result.attributions)
    return _check(
        "costs_and_turnover_reconciled",
        "Costs and turnover reconcile to the paisa: initial capital + price P&L - costs = "
        "final NAV, and every rebalance ledger balances.",
        residual == 0 and ledger_breaks == 0 and attribution_residual == 0,
        {
            "initial_capital_paise": result.initial_capital_paise,
            "price_pnl_paise": price_pnl,
            "total_cost_paise": costs["total_cost_paise"],
            "final_nav_paise": final_nav,
            "unexplained_paise": residual,
            "rebalance_ledger_breaks": ledger_breaks,
            "attribution_periods": len(result.attributions),
            "attribution_residual_paise": attribution_residual,
            "traded_notional_paise": costs["traded_notional_paise"],
            "cost_by_component_paise": costs["cost_by_component_paise"],
        },
    )


def check_missing_values(result: SimulationResult) -> Dict[str, Any]:
    by_reason: Dict[str, int] = {}
    coerced = imputed = unranked = unranked_entrants = 0
    held: set = set()
    for signal, portfolio in zip(result.signals, result.portfolios):
        frame = signal.observations.frame
        missing = frame.filter(pl.col("status") == STATUS_MISSING)
        coerced += missing.filter(pl.col("value").is_not_null()).height
        for reason, count in missing.group_by("missing_reason").len().iter_rows():
            by_reason[reason] = by_reason.get(reason, 0) + count
        diagnostics = signal.ranking.diagnostics
        imputed += diagnostics["ranked_with_imputed_group"]
        unranked += diagnostics["unranked"]
        ranked = set(signal.ranking.ranked_ids())
        now = set(portfolio.weights_ppm)
        unranked_entrants += len((now - held) - ranked)
        held = now
    return _check(
        "missing_values_handled_by_documented_policy",
        "Missing values stay missing with a reason code; instruments below the coverage "
        "minimum are unranked and never enter the portfolio; imputation is flagged.",
        coerced == 0 and unranked_entrants == 0,
        {
            "missing_observations_by_reason": dict(sorted(by_reason.items())),
            "missing_observations_carrying_a_value": coerced,
            "ranked_instrument_dates_with_an_imputed_group": imputed,
            "unranked_instrument_dates": unranked,
            "unranked_instruments_entering_a_portfolio": unranked_entrants,
        },
    )


def scenario_checks(
    context: Context, result: SimulationResult, demo_index: int
) -> List[Dict[str, Any]]:
    return [
        check_restatements(context, result),
        check_weights(result),
        check_rescaling(context, result.signals[demo_index]),
        check_reconciliation(result),
        check_missing_values(result),
    ]
