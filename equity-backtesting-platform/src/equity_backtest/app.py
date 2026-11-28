"""Use cases: the few things the command line and scripts actually do.

This is the only module that joins services to adapters. Services know nothing about
files; adapters know nothing about simulation.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._version import SCHEMA_VERSION
from .adapters import run_store
from .adapters.dataset_io import load_dataset
from .domain.contracts import check_schema_version
from .domain.dataset import Dataset, sha256_of
from .errors import BacktestError, ErrorCode
from .services.config import BacktestConfig, WalkForwardSettings
from .services.observability import JsonLogger
from .services.report import build_report, render_markdown, render_walk_forward_markdown
from .services.results import TABLES, BacktestResult
from .services.simulator import run_backtest
from .services.walkforward import walk_forward
from .strategies import REGISTRY, build_strategy
from .strategy import Strategy


def metrics_document(result: BacktestResult) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": result.run_id,
        "metrics": dict(result.metrics),
        "benchmark": dict(result.benchmark),
        "diagnostics": dict(result.diagnostics),
        "reconciliation": dict(result.reconciliation),
        "final_positions": dict(result.final_positions),
    }


def execute_run(
    dataset: Dataset,
    config: BacktestConfig,
    out_root: str | Path,
    *,
    strategy: Strategy | None = None,
    dataset_path: str | None = None,
    logger: JsonLogger | None = None,
) -> tuple[BacktestResult, Path]:
    """Run one backtest and write its run directory."""
    started = time.perf_counter()
    chosen = strategy or build_strategy(config.strategy_name, config.strategy_params)
    result = run_backtest(dataset, chosen, config, events=logger)
    report = build_report(result)
    run_dir = run_store.write_run(
        out_root,
        run_id=result.run_id,
        manifest=result.manifest,
        metrics=metrics_document(result),
        tables=result.tables(),
        report=report,
        report_markdown=render_markdown(report),
        runtime={
            "dataset_path": dataset_path,
            "correlation_id": logger.correlation_id if logger else None,
            "counters": dict(logger.counters) if logger else {},
            "timings": {
                **dict(result.runtime),
                "total_seconds": round(time.perf_counter() - started, 6),
            },
        },
    )
    if logger:
        logger.event("run_written", {"run_id": result.run_id, "run_dir": str(run_dir)})
    return result, run_dir


def execute_walk_forward(
    dataset: Dataset,
    config: BacktestConfig,
    settings: WalkForwardSettings,
    out_root: str | Path,
    *,
    logger: JsonLogger | None = None,
) -> tuple[dict[str, Any], Path]:
    """Run a walk-forward evaluation and write its report."""
    report = walk_forward(dataset, config, settings, events=logger)
    name = "walk-forward-" + report["result_hash"].split(":")[-1][:16]
    directory = Path(out_root) / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "walk_forward.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (directory / "walk_forward.md").write_text(
        render_walk_forward_markdown(report), encoding="utf-8"
    )
    if logger:
        logger.event("walk_forward_written", {"directory": str(directory)})
    return report, directory


def _check(name: str, expected: Any, actual: Any) -> dict[str, Any]:
    return {"check": name, "ok": expected == actual, "expected": expected, "actual": actual}


def verify_run(
    run_dir: str | Path,
    dataset_dir: str | Path | None = None,
    *,
    strategy: Strategy | None = None,
    logger: JsonLogger | None = None,
) -> dict[str, Any]:
    """Re-run a stored run from its manifest and compare everything that is hashed.

    Returns a report whose ``verified`` is true only if every check passed. The checks
    cover the data (is this the dataset the run used?), the code and configuration (does
    the same identity come out?), the results (does the same result hash come out?) and
    the stored files (do the tables and metrics on disk still match the manifest?).
    """
    manifest = run_store.read_manifest(run_dir)
    check_schema_version(manifest, "run manifest")
    for key in ("run_id", "config", "config_hash", "strategy", "dataset", "result_hash", "seed"):
        if key not in manifest:
            raise BacktestError(
                ErrorCode.INVALID_INPUT, f"run manifest is missing {key!r}", run_dir=str(run_dir)
            )
    if dataset_dir is None:
        dataset_dir = run_store.read_runtime(run_dir).get("dataset_path")
    if not dataset_dir:
        raise BacktestError(
            ErrorCode.SOURCE_UNAVAILABLE,
            "the run does not record where its dataset is; pass the dataset directory",
            run_dir=str(run_dir),
        )
    dataset = load_dataset(dataset_dir)
    config = BacktestConfig.from_dict(manifest["config"])
    name = manifest["strategy"].get("name")
    if strategy is None:
        if name not in REGISTRY:
            raise BacktestError(
                ErrorCode.MISSING_CAPABILITY,
                f"strategy {name!r} is not a built-in strategy, so it cannot be rebuilt from "
                "the manifest; verify it through the Python API and pass the strategy object",
                strategy=name,
            )
        strategy = build_strategy(config.strategy_name, config.strategy_params)

    checks = [
        _check(
            "dataset_content_hash", manifest["dataset"].get("content_hash"), dataset.content_hash
        )
    ]
    if checks[0]["ok"]:
        rerun = run_backtest(dataset, strategy, config, events=logger)
        fresh = rerun.manifest
        checks += [
            _check(
                "strategy_source_sha256",
                manifest["strategy"].get("source_sha256"),
                fresh["strategy"]["source_sha256"],
            ),
            _check("engine_version", manifest.get("engine_version"), fresh["engine_version"]),
            _check(
                "fill_model_version",
                manifest.get("fill_model_version"),
                fresh["fill_model_version"],
            ),
            _check("config_hash", manifest["config_hash"], fresh["config_hash"]),
            _check("run_id", manifest["run_id"], fresh["run_id"]),
            _check("result_hash", manifest["result_hash"], fresh["result_hash"]),
        ]
        stored_tables = run_store.read_tables(run_dir)
        checks.append(
            _check(
                "stored_tables_hash",
                manifest["result_hash"],
                sha256_of({table: stored_tables[table] for table in TABLES}),
            )
        )
        metrics_path = Path(run_dir) / "metrics.json"
        if metrics_path.exists():
            stored: Mapping[str, Any] = json.loads(metrics_path.read_text(encoding="utf-8"))
            checks.append(
                _check(
                    "stored_metrics_hash",
                    sha256_of(metrics_document(rerun)),
                    sha256_of(stored),
                )
            )
    verified = all(item["ok"] for item in checks)
    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "verification_report",
        "run_id": manifest["run_id"],
        "run_dir": str(run_dir),
        "dataset_dir": str(dataset_dir),
        "verified": verified,
        "checks": checks,
        "skipped": []
        if checks[0]["ok"]
        else ["the dataset differs from the one the run used, so the run was not repeated"],
    }
    if logger:
        logger.event(
            "run_verified" if verified else "run_verification_failed",
            {"run_id": manifest["run_id"], "failed": [c["check"] for c in checks if not c["ok"]]},
            level="INFO" if verified else "ERROR",
        )
    return report
