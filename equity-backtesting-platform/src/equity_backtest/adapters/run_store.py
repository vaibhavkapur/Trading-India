"""Run directories.

A run is written to ``<out>/<run_id>/``:

    manifest.json     identity and everything needed to reproduce the run
    metrics.json      metrics, benchmark comparison, diagnostics, reconciliation
    report.json       the full machine-readable report, with assumptions and caveats
    report.md         the same report for people
    tables/*.parquet  signals, orders, fills, ledger, equity, rejections,
                      corporate_actions, delistings
    runtime.json      timings and environment; the only file that differs between
                      two runs of the same inputs

The run id is derived from the configuration, the data and the seed, so re-running the
same inputs rewrites the same directory with the same contents.
"""

from __future__ import annotations

import json
import os
import platform
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

from .._version import __version__
from ..errors import BacktestError, ErrorCode

_S, _I = pl.Utf8, pl.Int64
TABLE_SCHEMAS: dict[str, dict[str, Any]] = {
    "signals": {
        "signal_id": _S,
        "strategy_id": _S,
        "instrument_id": _S,
        "decided_at": _S,
        "decided_session": _S,
        "target_weight": _S,
        "target_qty": _I,
    },
    "orders": {
        "order_id": _S,
        "signal_id": _S,
        "instrument_id": _S,
        "side": _S,
        "qty": _I,
        "filled_qty": _I,
        "status": _S,
        "reason": _S,
        "order_type": _S,
        "fill_policy": _S,
        "decided_at": _S,
        "decided_session": _S,
        "eligible_session": _S,
        "expires_session": _S,
        "closed_session": _S,
        "decision_price_e4": _I,
    },
    "fills": {
        "fill_id": _S,
        "order_id": _S,
        "instrument_id": _S,
        "side": _S,
        "qty": _I,
        "price_e4": _I,
        "reference_price_e4": _I,
        "notional_e4": _I,
        "slippage_e4": _I,
        "session_date": _S,
        "filled_at": _S,
        "fill_policy": _S,
        "bar_id": _S,
        "fee_schedule_id": _S,
        "charge_brokerage_e4": _I,
        "charge_stt_e4": _I,
        "charge_exchange_txn_e4": _I,
        "charge_sebi_e4": _I,
        "charge_stamp_duty_e4": _I,
        "charge_gst_e4": _I,
        "charge_total_e4": _I,
    },
    "ledger": {
        "seq": _I,
        "ts": _S,
        "session_date": _S,
        "kind": _S,
        "instrument_id": _S,
        "qty_delta": _I,
        "cash_delta_e4": _I,
        "receivable_delta_e4": _I,
        "ref": _S,
        "note": _S,
    },
    "equity": {
        "session_date": _S,
        "ts": _S,
        "cash_e4": _I,
        "receivable_e4": _I,
        "positions_value_e4": _I,
        "frozen_value_e4": _I,
        "equity_e4": _I,
        "stale_marks": _I,
    },
    "rejections": {
        "signal_id": _S,
        "instrument_id": _S,
        "session_date": _S,
        "reason": _S,
        "data_age_sessions": _I,
    },
    "corporate_actions": {
        "action_id": _S,
        "instrument_id": _S,
        "action_type": _S,
        "session_date": _S,
        "qty_before": _I,
        "ratio": _S,
        "pay_date": _S,
        "qty_after": _I,
        "cash_e4": _I,
    },
    "delistings": {
        "action_id": _S,
        "instrument_id": _S,
        "session_date": _S,
        "qty": _I,
        "terminal_value_e4": _I,
        "last_mark_e4": _I,
        "carried_value_e4": _I,
        "resolution": _S,
        "proceeds_e4": _I,
        "realized_pnl_e4": _I,
        "reason": _S,
    },
}


TABLES = tuple(TABLE_SCHEMAS)


def _partial(path: Path) -> Path:
    return path.with_name(path.name + ".partial")


def _write_text(path: Path, text: str) -> None:
    """Write a file so that a reader sees the old content or the new, never half of it."""
    partial = _partial(path)
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)


def _write_json(path: Path, value: Any) -> None:
    _write_text(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BacktestError(
            ErrorCode.SOURCE_UNAVAILABLE,
            f"cannot read {path.name}: {exc.strerror or exc}",
            path=str(path),
        ) from exc
    except json.JSONDecodeError as exc:
        raise BacktestError(
            ErrorCode.INVALID_INPUT, f"{path.name} is not valid JSON", path=str(path)
        ) from exc


def environment() -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "polars": pl.__version__,
        "engine": __version__,
        "argv0": Path(sys.argv[0]).name if sys.argv else None,
    }


def write_tables(tables: Mapping[str, list[dict[str, Any]]], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in TABLES:
        schema = TABLE_SCHEMAS[name]
        rows = tables[name]
        for row in rows:
            if set(row) != set(schema):
                raise RuntimeError(
                    f"table {name} row has columns {sorted(row)}, expected {sorted(schema)}"
                )
        frame = pl.DataFrame(
            {column: [row[column] for row in rows] for column in schema}, schema=schema
        )
        path = directory / f"{name}.parquet"
        frame.write_parquet(_partial(path))
        os.replace(_partial(path), path)


def read_tables(run_dir: str | Path) -> dict[str, list[dict[str, Any]]]:
    """The tables of a stored run, as the rows that were hashed."""
    directory = Path(run_dir) / "tables"
    out = {}
    for name in TABLES:
        path = directory / f"{name}.parquet"
        try:
            frame = pl.read_parquet(path)
        except OSError as exc:
            raise BacktestError(
                ErrorCode.SOURCE_UNAVAILABLE, f"run table {name} is missing", path=str(path)
            ) from exc
        except Exception as exc:
            raise BacktestError(
                ErrorCode.INVALID_INPUT,
                f"run table {name} is not a readable Parquet file",
                path=str(path),
            ) from exc
        out[name] = frame.to_dicts()
    return out


def read_manifest(run_dir: str | Path) -> dict[str, Any]:
    directory = Path(run_dir)
    if not directory.is_dir():
        raise BacktestError(
            ErrorCode.SOURCE_UNAVAILABLE,
            f"run directory {directory} does not exist",
            path=str(directory),
        )
    if not (directory / "manifest.json").exists():
        raise BacktestError(
            ErrorCode.SOURCE_UNAVAILABLE,
            f"{directory} has no manifest.json: it is not a run directory, or the write was "
            "interrupted; run the configuration again to complete it",
            path=str(directory),
        )
    manifest = _read_json(directory / "manifest.json")
    if not isinstance(manifest, dict):
        raise BacktestError(ErrorCode.INVALID_INPUT, "manifest.json must hold a JSON object")
    return manifest


def read_runtime(run_dir: str | Path) -> dict[str, Any]:
    path = Path(run_dir) / "runtime.json"
    return _read_json(path) if path.exists() else {}


def write_run(
    out_root: str | Path,
    *,
    run_id: str,
    manifest: Mapping[str, Any],
    metrics: Mapping[str, Any],
    tables: Mapping[str, list[dict[str, Any]]],
    report: Mapping[str, Any],
    report_markdown: str,
    runtime: Mapping[str, Any],
) -> Path:
    """Write one run. Everything except ``runtime.json`` is a function of the inputs.

    Each file is written under a temporary name and renamed into place, and
    ``manifest.json`` is written last. A run directory without a manifest is therefore an
    interrupted write, and ``read_manifest`` refuses it. Re-running the same inputs
    completes it: the directory name and every hashed file are functions of the inputs.
    """
    run_dir = Path(out_root) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    write_tables(tables, run_dir / "tables")
    _write_json(run_dir / "metrics.json", dict(metrics))
    _write_json(run_dir / "report.json", dict(report))
    _write_text(run_dir / "report.md", report_markdown)
    _write_json(
        run_dir / "runtime.json",
        {
            "run_id": run_id,
            "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "environment": environment(),
            **dict(runtime),
        },
    )
    _write_json(run_dir / "manifest.json", dict(manifest))
    return run_dir
