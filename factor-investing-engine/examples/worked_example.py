"""A worked example: three results of the fixture run, recomputed from the raw fixture tables.

Run from the project root:

    PYTHONPATH=src .venv/bin/python examples/worked_example.py            # print
    PYTHONPATH=src .venv/bin/python examples/worked_example.py --write    # refresh the JSON

The committed ``worked_example.json`` is checked against this script by the test suite. All
data is synthetic; nothing here is investment advice.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

import polars as pl

from factor_engine.config import EngineConfig, Settings
from factor_engine.domain.contracts import SIDE_BUY
from factor_engine.domain.money import PPM, paise_to_inr
from factor_engine.services.pipeline import Context, build_context, simulate
from factor_engine.services.simulation import SimulationResult

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path(__file__).with_name("worked_example.json")
RESTATED = "SYN-EQ-0001"
MARCH_2021 = date(2021, 3, 31)


def _earnings_yield(context: Context, result: SimulationResult, on: date) -> Dict[str, Any]:
    """Earnings yield of the restated instrument, rebuilt from the rows that were public."""
    signal_date = on
    signal = next(s for s in result.signals if s.signal_date == signal_date)
    lag = context.config.lags.fundamentals_fallback_lag_days
    known = (
        context.provider.fundamentals_as_of(signal.decision_time, lag)
        .filter(pl.col("instrument_id") == RESTATED)
        .sort("fiscal_period_end", descending=True)
        .head(4)
    )
    quarters: List[Dict[str, Any]] = [
        {
            "fiscal_period_end": row["fiscal_period_end"].isoformat(),
            "revision": row["revision"],
            "released_at_utc": row["available_at_utc"].isoformat() + "Z",
            "net_profit_paise": row["net_profit_paise"],
        }
        for row in known.iter_rows(named=True)
    ]
    ttm = sum(q["net_profit_paise"] for q in quarters)
    shares = known["shares_outstanding"][0]
    t = context.calendar.index_of(signal_date)
    close = int(context.prices.close_paise[t, context.prices.column(RESTATED)])
    market_cap = close * shares
    reported = signal.observations.frame.filter(
        (pl.col("instrument_id") == RESTATED) & (pl.col("factor_id") == "earnings_yield")
    ).row(0, named=True)
    recomputed = ttm / market_cap
    if abs(recomputed - reported["value"]) > 1e-15:
        raise AssertionError("worked example disagrees with the engine's earnings yield")
    return {
        "signal_date": signal_date.isoformat(),
        "decision_time_utc": signal.decision_time.isoformat().replace("+00:00", "Z"),
        "quarters_used": quarters,
        "ttm_net_profit_paise": ttm,
        "close_paise": close,
        "shares_outstanding": shares,
        "market_cap_paise": market_cap,
        "earnings_yield": recomputed,
        "engine_observation": {
            "value": reported["value"],
            "available_at_utc": reported["available_at_utc"].isoformat() + "Z",
            "status": reported["status"],
        },
    }


def restatement(context: Context, result: SimulationResult) -> Dict[str, Any]:
    rows = (
        context.provider.fundamentals_latest_unsafe(date(2021, 12, 31))
        .filter((pl.col("instrument_id") == RESTATED) & (pl.col("fiscal_period_end") == MARCH_2021))
        .row(0, named=True)
    )
    before = _earnings_yield(context, result, date(2021, 8, 31))
    after = _earnings_yield(context, result, date(2021, 9, 30))
    return {
        "what": f"{RESTATED} restated its March-2021 quarter; the restatement was released on "
        "2021-09-20. The signal of 2021-08-31 must use the original figure and the signal of "
        "2021-09-30 the restated one.",
        "restated_row": {
            "revision": rows["revision"],
            "published_at_utc": rows["published_at_utc"].isoformat() + "Z",
            "net_profit_paise": rows["net_profit_paise"],
        },
        "signal_before_release": before,
        "signal_after_release": after,
    }


def first_rebalance(result: SimulationResult) -> Dict[str, Any]:
    rebalance = result.rebalances[0]
    buys = sum(t.notional_paise for t in rebalance.trades if t.side == SIDE_BUY)
    sells = sum(t.notional_paise for t in rebalance.trades if t.side != SIDE_BUY)
    largest = max(rebalance.trades, key=lambda t: t.notional_paise)
    return {
        "what": "The first rebalance invests the initial capital. Cash moves by sells - buys - "
        "costs and NAV falls by exactly the costs.",
        "signal_date": rebalance.signal_date.isoformat(),
        "execution_date": rebalance.execution_date.isoformat(),
        "trades": len(rebalance.trades),
        "cash_before_paise": rebalance.cash_pre_paise,
        "buy_notional_paise": buys,
        "sell_notional_paise": sells,
        "costs_paise": rebalance.costs_paise,
        "total_cost_paise": rebalance.total_cost_paise,
        "cash_after_paise": rebalance.cash_post_paise,
        "cash_identity": f"{rebalance.cash_pre_paise} + {sells} - {buys} - "
        f"{rebalance.total_cost_paise} = {rebalance.cash_post_paise}",
        "nav_before_paise": rebalance.nav_pre_paise,
        "nav_after_paise": rebalance.nav_post_paise,
        "nav_identity": f"{rebalance.nav_pre_paise} - {rebalance.total_cost_paise} = "
        f"{rebalance.nav_post_paise}",
        "one_way_turnover_ppm": rebalance.turnover_ppm,
        "largest_fill": {
            "instrument_id": largest.instrument_id,
            "side": largest.side,
            "quantity": largest.quantity,
            "price_paise": largest.price_paise,
            "notional_paise": largest.notional_paise,
            "costs_paise": largest.costs_paise,
        },
    }


def demo_portfolio(context: Context, result: SimulationResult) -> Dict[str, Any]:
    demo_date = context.config.report.demo_date
    index = next(i for i, s in enumerate(result.signals) if s.signal_date == demo_date)
    portfolio = result.portfolios[index]
    ordered = sorted(portfolio.weights_ppm.items(), key=lambda item: (-item[1], item[0]))
    return {
        "what": "Target weights decided on the demo signal date, in parts per million.",
        "signal_date": demo_date.isoformat(),
        "holdings": len(ordered),
        "five_largest_ppm": dict(ordered[:5]),
        "invested_ppm": sum(portfolio.weights_ppm.values()),
        "cash_ppm": portfolio.cash_ppm,
        "total_ppm": sum(portfolio.weights_ppm.values()) + portfolio.cash_ppm,
        "name_cap_ppm": portfolio.name_cap_ppm,
        "sector_cap_ppm": portfolio.sector_cap_ppm,
        "sector_weights_ppm": portfolio.sector_weights_ppm(),
        "planned_one_way_turnover": portfolio.diagnostics["planned_turnover"],
        "turnover_cap": context.config.portfolio.turnover_cap_ppm / PPM,
    }


def build(context: Context, result: SimulationResult) -> Dict[str, Any]:
    final_nav = result.nav["nav_paise"][-1]
    document = {
        "disclaimer": "Synthetic data with planted factor premia. Simulated fills only. Not "
        "investment advice.",
        "request": {
            "command": "python -m factor_engine report",
            "trading_mode": context.settings.trading_mode,
            "config": "config/baseline.toml",
            "config_sha256": context.config.sha256(),
            "dataset_id": context.provider.dataset_id,
        },
        "result_summary": {
            "initial_capital_inr": paise_to_inr(result.initial_capital_paise),
            "final_nav_inr": paise_to_inr(final_nav),
            "rebalances": len(result.rebalances),
        },
        "restated_fundamental": restatement(context, result),
        "first_rebalance_ledger": first_rebalance(result),
        "demo_date_portfolio": demo_portfolio(context, result),
    }
    normalised: Dict[str, Any] = json.loads(json.dumps(document, sort_keys=True, allow_nan=False))
    return normalised


def main(argv: List[str]) -> int:
    config = EngineConfig.from_file(ROOT / "config" / "baseline.toml")
    settings = Settings(fixtures_dir=str(ROOT / config.data.fixtures_dir))
    context = build_context(settings, config)
    text = json.dumps(build(context, simulate(context, config)), indent=2, sort_keys=True) + "\n"
    if "--write" in argv:
        OUTPUT.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
