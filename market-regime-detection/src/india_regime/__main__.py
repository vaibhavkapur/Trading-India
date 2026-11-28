"""Command-line fixture replay, export, and demonstration."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import tempfile
import time
import uuid
from datetime import timedelta
from pathlib import Path

from .adapter import Panel, fixture_mode, ingest
from .contracts import Config, RegimeError, read_json, require, session_close, stable_id, utc
from .engine import replay
from .fixtures import generate

ROOT = Path(__file__).resolve().parents[2]
ASSUMPTIONS = {
    "universe": "Synthetic cash equities with fixed membership and a fictional index.",
    "clock": "Scheduled weekdays, 15:30 IST close and 15:35 IST decision. No holiday model.",
    "availability": "A late or missing panel never revises a published feature.",
    "scores": "Soft centroid memberships. No empirical probability calibration.",
    "paper": "Fractional index proxy, long only from next open through close. Fees on both legs. Missing marks excluded and counted.",
    "rights": "Synthetic fixtures only. Broker access and entitlements unverified.",
}


def write_json(path, data):
    """Publish only completed files, even across concurrent runs and exceptions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as out:
            tmp = Path(out.name)
            json.dump(data, out, sort_keys=True, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def summarize(report):
    evaluation = report["evaluation"]
    return {
        "run_id": report["run_id"],
        "models": len(report["models"]),
        "drift_events": len(report["drift_events"]),
        "holdout_sessions": evaluation["holdout_sessions"],
        "fixture_recovery": evaluation.get("fixture_recovery"),
        "diagnostics": report["diagnostics"],
    }


def command(args):
    fixture_mode(os.environ.get("TRADING_MODE", "fixture"))
    config = Config.load(args.config)
    recipe = truth = None
    if args.panel is not None:
        raw = read_json(args.panel)
    else:
        recipe = read_json(args.recipe or ROOT / "fixtures/cash.v1.json")
        raw, truth = generate(recipe)
    panel = ingest(raw, args.capability)
    if args.action == "export-fixture":
        require(args.output is not None, "export-fixture requires an output path")
        write_json(args.output, raw)
        return {"schema_version": raw["schema_version"], "sessions": len(panel.calendar)}
    if args.as_of:
        end = utc(args.as_of)
        calendar = tuple(
            s for s in panel.calendar if session_close(s) + timedelta(minutes=5) <= end
        )
        require(calendar, "no completed decision at cutoff", "source_unavailable")
        sessions = set(calendar)
        panel = Panel(
            calendar,
            {s: b for s, b in panel.bars.items() if s in sessions and b.ingested_at <= end},
            panel.members,
        )
    report = replay(panel, config, truth)
    report["assumptions"] = ASSUMPTIONS
    report["fixture_recipe"] = recipe
    report["members"] = panel.members
    report["snapshot_id"] = stable_id("panel", raw)
    report["run_id"] = stable_id(
        "run",
        [report["schema_version"], report["snapshot_id"], report["config"], args.as_of, recipe],
    )
    report["environment"] = {
        "implementation": platform.python_implementation(),
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
    }
    if args.output:
        write_json(args.output, report)
    summary = summarize(report)
    if args.action == "demo":
        first = next((r for r in report["estimates"] if r["reason"] == "low_confidence"), None)
        summary["abstention_example"] = first
        # Exercise the same ingestion and decision path with a missing last panel.
        last = panel.calendar[-1]
        partial = Panel(
            panel.calendar, {k: v for k, v in panel.bars.items() if k != last}, panel.members
        )
        failure = replay(partial, config)["estimates"][-1]
        summary["missing_close_example"] = failure
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "demo", "export-fixture"])
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--recipe", type=Path)
    sources.add_argument("--panel", type=Path, help="versioned local cash-panel JSON")
    parser.add_argument("--capability", default="cash_daily")
    parser.add_argument("--config", type=Path, default=ROOT / "config/default.v1.json")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--as-of", help="inclusive UTC decision cutoff (YYYY-MM-DDThh:mm:ssZ)")
    args = parser.parse_args(argv)
    started = time.monotonic()
    log = {"correlation_id": uuid.uuid4().hex, "job": args.action, "jobs": 1}
    try:
        if args.output:
            inputs = [args.config, args.panel or args.recipe or ROOT / "fixtures/cash.v1.json"]
            require(
                all(args.output.resolve() != p.resolve() for p in inputs),
                "output overlaps an input",
            )
        if args.action == "export-fixture":
            require(not args.as_of, "fixture export takes a whole snapshot")
        result = command(args)
        print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
        log.update(status="success", successes=1)
        return 0
    except (RegimeError, OSError) as exc:
        log.update(
            status="failed",
            failures=1,
            error_code=exc.code if isinstance(exc, RegimeError) else "output_unavailable",
            diagnostic=str(exc) if isinstance(exc, RegimeError) else "local output unavailable",
        )
        return 1
    finally:
        log["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        print(json.dumps(log, sort_keys=True), file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
