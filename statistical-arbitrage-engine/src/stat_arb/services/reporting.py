"""Machine-readable report exporter and DuckDB run ledger persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import duckdb

from stat_arb.services.robustness import WalkForwardRunResult, collect_all_trades


def export_report_json(result: WalkForwardRunResult, output_path: Path) -> Path:
    """Write redacted machine-readable RobustnessReport JSON to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = result.report.to_dict()
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def persist_run_to_duckdb(result: WalkForwardRunResult, db_path: Path) -> Path:
    """Persist run summary, fold metrics, and paper trade ledger to DuckDB."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                report_id VARCHAR PRIMARY KEY,
                schema_version VARCHAR,
                generated_at_utc VARCHAR,
                execution_mode VARCHAR,
                aggregate_gross_pnl_inr VARCHAR,
                aggregate_total_costs_inr VARCHAR,
                aggregate_net_pnl_inr VARCHAR,
                aggregate_net_return_pct DOUBLE,
                aggregate_sharpe_net DOUBLE,
                total_trades INTEGER,
                contains_hypothetical_shorts BOOLEAN
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS fold_metrics (
                report_id VARCHAR,
                fold_id VARCHAR,
                fold_index INTEGER,
                train_start VARCHAR,
                train_end VARCHAR,
                test_start VARCHAR,
                test_end VARCHAR,
                universe_size INTEGER,
                candidate_pairs_tested INTEGER,
                trades_executed INTEGER,
                gross_pnl_inr VARCHAR,
                total_costs_inr VARCHAR,
                net_pnl_inr VARCHAR,
                net_return_pct DOUBLE,
                contains_hypothetical_shorts BOOLEAN
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_trades (
                report_id VARCHAR,
                trade_id VARCHAR,
                pair_id VARCHAR,
                fit_id VARCHAR,
                direction INTEGER,
                entry_date VARCHAR,
                exit_date VARCHAR,
                holding_days INTEGER,
                gross_pnl_inr VARCHAR,
                total_cost_inr VARCHAR,
                net_pnl_inr VARCHAR,
                feasibility VARCHAR,
                is_hypothetical BOOLEAN,
                exit_reason VARCHAR
            )
            """
        )

        rep = result.report
        conn.execute(
            "INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                rep.report_id,
                rep.schema_version,
                rep.generated_at_utc.isoformat(),
                rep.execution_mode,
                str(rep.aggregate_gross_pnl_inr),
                str(rep.aggregate_total_costs_inr),
                str(rep.aggregate_net_pnl_inr),
                rep.aggregate_net_return_pct,
                rep.aggregate_sharpe_net,
                rep.total_trades,
                rep.contains_hypothetical_shorts,
            ],
        )

        for fm in rep.folds:
            conn.execute(
                "INSERT INTO fold_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    rep.report_id,
                    fm.fold_id,
                    fm.fold_index,
                    fm.train_start.isoformat(),
                    fm.train_end.isoformat(),
                    fm.test_start.isoformat(),
                    fm.test_end.isoformat(),
                    fm.universe_size,
                    fm.candidate_pairs_tested,
                    fm.trades_executed,
                    str(fm.gross_pnl_inr),
                    str(fm.total_costs_inr),
                    str(fm.net_pnl_inr),
                    fm.net_return_pct,
                    fm.contains_hypothetical_shorts,
                ],
            )

        for trd in collect_all_trades(result):
            conn.execute(
                "INSERT INTO paper_trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    rep.report_id,
                    trd.trade_id,
                    trd.pair_id,
                    trd.fit_id,
                    trd.direction,
                    trd.entry_date.isoformat(),
                    trd.exit_date.isoformat(),
                    trd.holding_days,
                    str(trd.gross_pnl_inr),
                    str(trd.costs.total_cost_inr),
                    str(trd.net_pnl_inr),
                    trd.feasibility.value,
                    trd.is_hypothetical,
                    trd.exit_reason,
                ],
            )
    finally:
        conn.close()
    return db_path


def format_text_summary(result: WalkForwardRunResult, output_path: Optional[Path] = None) -> str:
    rep = result.report
    lines = [
        f"Nifty Statistical Arbitrage Engine — Report {rep.report_id}",
        f"Mode: {rep.execution_mode} | Schema: {rep.schema_version} | Folds: {len(rep.folds)}",
        f"Aggregate Gross PnL: INR {rep.aggregate_gross_pnl_inr} | Costs: INR {rep.aggregate_total_costs_inr} | Net PnL: INR {rep.aggregate_net_pnl_inr}",
        f"OOS Net Return: {rep.aggregate_net_return_pct:.2f}% | Net Sharpe: {rep.aggregate_sharpe_net} | Max DD: {rep.aggregate_max_drawdown_pct:.2f}% | Trades: {rep.total_trades}",
        f"Contains Hypothetical Shorts: {rep.contains_hypothetical_shorts}",
    ]
    for fm in rep.folds:
        lines.append(
            f"  Fold {fm.fold_index} [{fm.test_start}..{fm.test_end}]: "
            f"selected={list(fm.selected_pairs)} feasible={list(fm.feasible_pairs)} "
            f"infeasible={list(fm.infeasible_pairs.keys())} trades={fm.trades_executed} net=INR {fm.net_pnl_inr}"
        )
    if rep.baselines:
        lines.append("Baselines:")
        for b in rep.baselines:
            lines.append(
                f"  - {b.baseline_name}: return={b.total_net_return_pct:.2f}% "
                f"(excess={b.excess_return_vs_baseline_pct:+.2f}%)"
            )
    if rep.bootstrap_intervals:
        lines.append("Block-Bootstrap 95% Uncertainty Intervals:")
        for bi in rep.bootstrap_intervals:
            lines.append(
                f"  - {bi.metric_name}: {bi.point_estimate:.4f} [{bi.ci_lower_95:.4f}, {bi.ci_upper_95:.4f}]"
            )
    if output_path is not None:
        lines.append(f"Report written to: {output_path}")
    return "\n".join(lines)
