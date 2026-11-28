"""Run reports.

A report states what was measured, the assumptions the simulator always makes, and the
caveats that apply to this particular run. Caveats are derived from the run itself: a
run with no volume cap is told it assumed unlimited liquidity, a run that carried a
delisted holding at a frozen price is told how much of its equity that is.

Nothing here judges whether a strategy is good. The figures are simulated.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .._version import SCHEMA_VERSION
from ..domain.money import fmt_inr
from .results import BacktestResult

DISCLAIMER = (
    "SIMULATED RESULTS. Hypothetical trades against synthetic or historical data. No "
    "orders were placed, no profitability is implied, and nothing here is investment "
    "advice."
)

# What the simulator assumes on every run. The ids are stable so that reports can be
# compared; docs/assumptions.md explains each one.
ASSUMPTIONS: tuple[tuple[str, str], ...] = (
    (
        "A-CLOCK",
        "A strategy decides after a session's close, using only bars whose available_at "
        "is not later than the decision time. Its orders are first eligible at a later "
        "session; the deciding bar can never fill them.",
    ),
    (
        "A-FILL",
        "Fills come from daily bars. Each order fills at one reference price per session "
        "(the open, the close, or the bar's OHLC average, as configured), moved against "
        "the order by the configured slippage and rounded to the tick against the order. "
        "There is no order book, queue position, intraday path or price band.",
    ),
    (
        "A-VOLUME",
        "When a participation cap is set, all orders in an instrument share that fraction "
        "of the session's volume; the remainder waits for the next session until the "
        "order expires. The fill price does not depend on the order's size.",
    ),
    (
        "A-CASH",
        "Long only, no leverage, no short selling. Sale proceeds are usable in the same "
        "session; settlement cycles and margin are not modelled. Buys that cash cannot "
        "cover are cut down to what it can, charges included.",
    ),
    (
        "A-COSTS",
        "Charges come from the dataset's effective-dated fee schedules: brokerage, STT, "
        "exchange transaction charge, SEBI fee, stamp duty and GST. Depository charges, "
        "taxes on gains and account-level fees are not modelled.",
    ),
    (
        "A-CORPORATE-ACTIONS",
        "Splits and bonuses change the share count before the open of the ex-date and "
        "leave the cost basis unchanged; a fractional entitlement is paid in cash at the "
        "previous close restated for the action. Dividends are accrued on the ex-date for "
        "the shares held before the open and paid in cash on the pay date, gross of any "
        "tax deducted at source. A strategy's price history is restated for a split or "
        "bonus once the action has both taken effect and been published; dividends are "
        "not restated.",
    ),
    (
        "A-DELISTING",
        "A delisted holding is paid out at the recorded terminal value. If none is "
        "recorded, it is either carried at its last mark and flagged, or written off, as "
        "configured. It is never dropped from the books.",
    ),
    (
        "A-MARKS",
        "Positions are valued at the session's close. An instrument with no bar that day "
        "keeps its last close and is counted as a stale mark.",
    ),
    (
        "A-MONEY",
        "Money is held as integers in units of 0.0001 INR. Fields ending in _e4 are in "
        "those units. Ratios such as returns are floats rounded to ten decimal places.",
    ),
)


def _pct(value: Any) -> str:
    return "n/a" if value is None else f"{value * 100:.2f}%"


def _num(value: Any, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def caveats_for(result: BacktestResult) -> list[dict[str, str]]:
    """Caveats that follow from this run's data, configuration and outcome."""
    manifest, metrics, diag = result.manifest, result.metrics, result.diagnostics
    config = result.config
    out: list[dict[str, str]] = []

    def add(code: str, text: str) -> None:
        out.append({"code": code, "text": text})

    if str(manifest["dataset"]["source"]).startswith("synthetic"):
        add(
            "SYNTHETIC_DATA",
            "All prices, volumes, corporate actions, the calendar and the benchmark are "
            "synthetic. The figures describe the generator and the simulator's mechanics, "
            "not any real market.",
        )
    cost = manifest["cost_model"]
    if cost.get("model") == "zero":
        add("COSTS_DISABLED", "The run used the zero-cost model. Its P&L is before all charges.")
    elif cost.get("schedules_verified") is False:
        add(
            "FEE_RATES_UNVERIFIED",
            "The fee schedules used are marked unverified. Their rates are illustrative "
            "and have not been checked against current exchange, SEBI or state notices.",
        )
    if config.execution.max_participation_rate is None:
        add(
            "UNLIMITED_LIQUIDITY",
            "No participation cap was set, so every order filled in full regardless of "
            "the session's volume.",
        )
    elif diag["order_sessions_limited_by_volume"]:
        add(
            "VOLUME_LIMITED",
            f"The participation cap cut fills on {diag['order_sessions_limited_by_volume']} "
            "order-session(s). The strategy held less than its targets on those days.",
        )
    if config.execution.slippage_bps == "0" and config.execution.slippage_jitter_bps == "0":
        add("NO_SLIPPAGE", "Slippage was set to zero. Fills are at the bar's reference price.")
    frozen = metrics["unresolved_delisted_value_e4"]
    if frozen:
        add(
            "UNRESOLVED_DELISTING",
            f"{fmt_inr(frozen)} of final equity is a delisted holding with no recorded "
            "terminal value, carried at its last mark. It may be worth less, or nothing. "
            f"Final equity without it is "
            f"{fmt_inr(metrics['final_equity_excluding_unresolved_e4'])}.",
        )
    written_off = [d for d in result.delistings if d["resolution"] == "WRITTEN_OFF"]
    if written_off:
        add(
            "DELISTING_WRITTEN_OFF",
            f"{len(written_off)} delisted holding(s) had no recorded terminal value and "
            "were written off to zero by configuration.",
        )
    if diag["stale_marks"]:
        add(
            "STALE_MARKS",
            f"{diag['stale_marks']} position-session(s) were valued at an earlier close "
            "because the instrument had no bar that day.",
        )
    if diag["order_sessions_without_bar"] or diag["order_sessions_without_volume"]:
        add(
            "ORDERS_WITHOUT_MARKET",
            f"Orders waited on {diag['order_sessions_without_bar']} order-session(s) with "
            f"no bar and {diag['order_sessions_without_volume']} with zero volume.",
        )
    if metrics["rejected_signals"]:
        add(
            "SIGNALS_REJECTED",
            f"{metrics['rejected_signals']} signal(s) were not turned into orders; the "
            "rejections table gives the reason for each.",
        )
    if diag["orders_limited_by_cash"]:
        add(
            "CASH_LIMITED",
            f"{diag['orders_limited_by_cash']} buy order(s) were cut down or cancelled for "
            "lack of cash.",
        )
    if diag["actions_published_after_effect"]:
        add(
            "LATE_CORPORATE_ACTIONS",
            f"{diag['actions_published_after_effect']} corporate action(s) were published "
            "after they took effect. Holdings were adjusted on the effective date, as the "
            "venue would; the strategy's price history was restated only once the action "
            "was published, so until then it showed the unexplained price change.",
        )
    gaps = diag["data_coverage"].get("missing_bars", 0)
    if gaps:
        add(
            "DATA_GAPS",
            f"{gaps} expected bar(s) are missing for listed instruments on trading days. "
            "They are treated as no trading, not filled in.",
        )
    benchmark = result.benchmark
    if not benchmark.get("available"):
        add("NO_BENCHMARK", f"No benchmark comparison: {benchmark.get('reason')}.")
    elif benchmark.get("kind") == "price_index":
        add(
            "PRICE_INDEX_BENCHMARK",
            "The benchmark is a price index: it excludes dividends and pays no costs, "
            "while the strategy receives dividends and pays charges.",
        )
    add(
        "SINGLE_PATH",
        "This is one run over one history with one set of parameters. It says nothing "
        "about other periods, and choosing parameters on this window would overfit it; "
        "use walk-forward evaluation for that.",
    )
    if metrics["sessions"] < 252:
        add(
            "SHORT_SAMPLE",
            f"The run covers {metrics['sessions']} sessions. Annualised figures over less "
            "than a year are unstable.",
        )
    return out


def build_report(result: BacktestResult) -> dict[str, Any]:
    """The machine-readable report for one run."""
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "backtest_report",
        "disclaimer": DISCLAIMER,
        "run_id": result.run_id,
        "manifest": dict(result.manifest),
        "metrics": dict(result.metrics),
        "benchmark": dict(result.benchmark),
        "reconciliation": dict(result.reconciliation),
        "diagnostics": dict(result.diagnostics),
        "final_positions": dict(result.final_positions),
        "delistings": [dict(row) for row in result.delistings],
        "assumptions": [{"id": key, "text": text} for key, text in ASSUMPTIONS],
        "caveats": caveats_for(result),
        "units": {
            "money": "integers in units of 0.0001 INR in fields ending _e4",
            "returns": "fractions, not percentages",
            "timestamps": "UTC; session dates are Asia/Kolkata calendar dates",
        },
    }


def _table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    manifest, metrics = report["manifest"], report["metrics"]
    config, dataset, benchmark = manifest["config"], manifest["dataset"], report["benchmark"]
    execution = config["execution"]
    lines = [
        f"# Backtest report `{report['run_id']}`",
        "",
        f"> {report['disclaimer']}",
        "",
        "## Identity",
        "",
    ]
    lines += _table(
        ("Field", "Value"),
        [
            ("Run id", f"`{report['run_id']}`"),
            ("Mode", config["mode"]),
            ("Strategy", f"`{manifest['strategy']['name']}` {manifest['strategy']['params']}"),
            ("Window", f"{config['start_date']} to {config['end_date']}"),
            ("Seed", str(manifest["seed"])),
            ("Dataset", f"`{dataset['dataset_id']}` ({dataset['source']})"),
            ("Dataset hash", f"`{dataset['content_hash']}`"),
            ("Calendar", f"`{dataset['calendar_id']}` version `{dataset['calendar_version']}`"),
            ("Config hash", f"`{manifest['config_hash']}`"),
            ("Result hash", f"`{manifest['result_hash']}`"),
            (
                "Engine",
                f"{manifest['engine_version']}, fill model {manifest['fill_model_version']}",
            ),
        ],
    )
    lines += ["", "## Execution settings", ""]
    lines += _table(
        ("Setting", "Value"),
        [
            ("Fill policy", execution["fill_policy"]),
            ("Execution lag", f"{execution['execution_lag_sessions']} session(s)"),
            (
                "Slippage",
                f"{execution['slippage_bps']} bps + up to "
                f"{execution['slippage_jitter_bps']} bps seeded jitter",
            ),
            ("Participation cap", str(execution["max_participation_rate"] or "none")),
            ("Order lifetime", f"{execution['order_ttl_sessions']} session(s)"),
            ("Cost model", f"{config['costs']['model']} ({config['costs']['product']})"),
            ("Unknown delisting value", config["delisting"]["unknown_terminal_value"]),
        ],
    )
    lines += ["", "## Results", ""]
    lines += _table(
        ("Measure", "Value"),
        [
            ("Sessions", str(metrics["sessions"])),
            ("Initial cash", fmt_inr(metrics["initial_cash_e4"])),
            ("Final equity", fmt_inr(metrics["final_equity_e4"])),
            ("Net P&L", fmt_inr(metrics["net_pnl_e4"])),
            ("Total return", _pct(metrics["total_return"])),
            ("CAGR", _pct(metrics["cagr"])),
            ("Annualised volatility", _pct(metrics["annualised_volatility"])),
            ("Sharpe", _num(metrics["sharpe"])),
            ("Sortino", _num(metrics["sortino"])),
            ("Max drawdown", _pct(metrics["max_drawdown"])),
            ("Turnover (traded value / mean equity)", _num(metrics["turnover"])),
        ],
    )
    lines += ["", "## Where the P&L came from", ""]
    lines += _table(
        ("Component", "Amount"),
        [
            ("Realized P&L", fmt_inr(metrics["realized_pnl_e4"])),
            ("Unrealized P&L", fmt_inr(metrics["unrealized_pnl_e4"])),
            ("Dividends", fmt_inr(metrics["dividends_e4"])),
            ("Charges", "-" + fmt_inr(metrics["charges_e4"])),
            ("**Net P&L**", f"**{fmt_inr(metrics['net_pnl_e4'])}**"),
            ("Slippage cost, already inside the P&L above", fmt_inr(metrics["slippage_e4"])),
        ],
    )
    lines += ["", "Charges by component:", ""]
    lines += _table(
        ("Charge", "Amount"),
        [(name, fmt_inr(value)) for name, value in metrics["charges_by_component_e4"].items()],
    )
    lines += ["", "## Activity", ""]
    statuses = ", ".join(f"{k} {v}" for k, v in metrics["orders_by_status"].items() if v)
    lines += _table(
        ("Item", "Count"),
        [
            ("Signals", str(metrics["signals"])),
            ("Orders", f"{metrics['orders']} ({statuses or 'none'})"),
            ("Fills", str(metrics["fills"])),
            ("Rejected signals", str(metrics["rejected_signals"])),
            ("Traded value", fmt_inr(metrics["traded_value_e4"])),
            ("Ledger reconciled", str(report["reconciliation"].get("reconciled"))),
        ],
    )
    lines += ["", "## Benchmark", ""]
    if benchmark.get("available"):
        lines += _table(
            ("Measure", "Value"),
            [
                (
                    "Benchmark",
                    f"{benchmark.get('name')} (`{benchmark.get('benchmark_id')}`, "
                    f"{benchmark.get('kind')})",
                ),
                ("Basis", str(benchmark.get("basis"))),
                ("Strategy return", _pct(benchmark.get("strategy_return"))),
                ("Benchmark return", _pct(benchmark.get("benchmark_return"))),
                ("Excess return", _pct(benchmark.get("excess_return"))),
                ("Tracking error", _pct(benchmark.get("tracking_error"))),
                ("Information ratio", _num(benchmark.get("information_ratio"))),
                ("Beta", _num(benchmark.get("beta"))),
                ("Correlation", _num(benchmark.get("correlation"))),
            ],
        )
    else:
        lines.append(f"Not available: {benchmark.get('reason')}.")
    if report["delistings"]:
        lines += ["", "## Delisted holdings", ""]
        lines += _table(
            ("Instrument", "Date", "Shares", "Resolution", "Proceeds", "Carried value"),
            [
                (
                    f"`{row['instrument_id']}`",
                    row["session_date"],
                    str(row["qty"]),
                    row["resolution"],
                    "n/a" if row["proceeds_e4"] is None else fmt_inr(row["proceeds_e4"]),
                    "n/a" if row["carried_value_e4"] is None else fmt_inr(row["carried_value_e4"]),
                )
                for row in report["delistings"]
            ],
        )
    lines += ["", "## Caveats for this run", ""]
    lines += [f"- **{item['code']}**: {item['text']}" for item in report["caveats"]]
    lines += ["", "## Assumptions the simulator always makes", ""]
    lines += [f"- **{item['id']}**: {item['text']}" for item in report["assumptions"]]
    lines += [
        "",
        "## Reproduce",
        "",
        "```",
        "python -m equity_backtest verify <this run directory> --dataset <dataset directory>",
        "```",
        "",
        "The command re-runs the stored configuration and compares every hash.",
        "",
    ]
    return "\n".join(lines)


def render_walk_forward_markdown(report: Mapping[str, Any]) -> str:
    aggregate, settings = report["aggregate"], report["settings"]
    objective = settings["objective"]
    lines = [
        "# Walk-forward report",
        "",
        f"> {report['disclaimer']}",
        "",
        f"- Strategy: `{report['strategy']}`, base parameters {report['base_params']}",
        f"- Dataset: `{report['dataset']['dataset_id']}` (`{report['dataset']['content_hash']}`)",
        f"- Seed: {report['seed']}",
        f"- Windows: {settings['train_sessions']} training sessions, "
        f"{settings['test_sessions']} test sessions, step {settings['step_sessions']}",
        f"- Objective: {objective}",
        f"- Parameter grid: {settings['param_grid']}",
        f"- Result hash: `{report['result_hash']}`",
        "",
        "## Folds",
        "",
    ]
    lines += _table(
        (
            "Fold",
            "Train",
            "Test",
            "Chosen parameters",
            f"In-sample {objective}",
            f"Out-of-sample {objective}",
            "Out-of-sample return",
            "Benchmark return",
        ),
        [
            (
                str(fold["index"]),
                f"{fold['train']['start']} to {fold['train']['end']}",
                f"{fold['test']['start']} to {fold['test']['end']}",
                str(fold["chosen_params"]),
                _num(fold["chosen_objective_in_sample"], 3),
                _num(fold["out_of_sample_objective"], 3),
                _pct(fold["out_of_sample"]["total_return"]),
                _pct(fold["benchmark"].get("benchmark_return")),
            )
            for fold in report["folds"]
        ],
    )
    lines += ["", "## Out of sample, all folds chained", ""]
    lines += _table(
        ("Measure", "Value"),
        [
            ("Folds", str(aggregate["folds"])),
            ("Backtests run", str(aggregate["backtests_run"])),
            ("Sessions", str(aggregate["out_of_sample_sessions"])),
            (
                "Window",
                f"{aggregate['out_of_sample_first_session']} to "
                f"{aggregate['out_of_sample_last_session']}",
            ),
            ("Total return", _pct(aggregate["out_of_sample_total_return"])),
            ("Sharpe", _num(aggregate["out_of_sample_sharpe"])),
            ("Max drawdown", _pct(aggregate["out_of_sample_max_drawdown"])),
            ("Benchmark total return", _pct(aggregate["benchmark_total_return"])),
            ("Excess return", _pct(aggregate["excess_return"])),
            (f"Mean in-sample {objective}", _num(aggregate["mean_in_sample_objective"], 3)),
            (f"Mean out-of-sample {objective}", _num(aggregate["mean_out_of_sample_objective"], 3)),
        ],
    )
    lines += ["", "## Caveats", ""]
    lines += [f"- {text}" for text in report["caveats"]]
    lines.append("")
    return "\n".join(lines)
