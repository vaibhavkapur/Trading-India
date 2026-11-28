#!/usr/bin/env python3
"""Failure demo: break things on purpose and show that each one is refused cleanly.

    PYTHONPATH=src python examples/failure_demo.py

Each case runs the real command line in a subprocess, in a scratch directory, and checks
three things: the exit status, the error code on stderr, and that no result was written.
The script exits 0 only if every failure was refused in the expected way.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SPEC = {
    "dataset": "data",
    "backtest": {
        "schema_version": "1.0.0",
        "start_date": "2023-01-02",
        "end_date": "2023-06-30",
        "initial_cash": "10000000",
        "seed": 1,
        "strategy": {"name": "equal_weight_hold", "params": {"invest_fraction": "0.9"}},
        "execution": {"slippage_bps": "5"},
    },
}


class Scratch:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.rows: list[dict] = []

    def cli(self, *arguments: str, env: dict | None = None) -> subprocess.CompletedProcess:
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in ("TRADING_MODE", "EBP_RUNS_DIR", "EBP_LOG_LEVEL", "EBP_DEBUG")
        }
        environment["PYTHONPATH"] = str(ROOT / "src")
        environment.update(env or {})
        return subprocess.run(  # noqa: S603 - fixed arguments, our own interpreter
            [sys.executable, "-m", "equity_backtest", *arguments],
            cwd=self.directory,
            env=environment,
            capture_output=True,
            text=True,
        )

    def spec(self, name: str, edit=None) -> str:
        document = copy.deepcopy(SPEC)
        if edit:
            edit(document)
        (self.directory / name).write_text(json.dumps(document))
        return name

    def runs_written(self) -> list[str]:
        runs = self.directory / "runs"
        if not runs.exists():
            return []
        return sorted(path.name for path in runs.iterdir() if path.name != "status")

    def expect(self, case, completed, code, exit_code, *, runs_before) -> None:
        lines = completed.stderr.strip().splitlines()
        try:
            error = json.loads(lines[-1])["error"]
        except (IndexError, KeyError, ValueError):
            error = {"code": None, "message": completed.stderr.strip()[-200:]}
        nothing_written = self.runs_written() == runs_before
        self.rows.append(
            {
                "case": case,
                "expected_code": code,
                "observed_code": error["code"],
                "expected_exit": exit_code,
                "observed_exit": completed.returncode,
                "no_result_written": nothing_written,
                "message": error["message"],
                "ok": error["code"] == code
                and completed.returncode == exit_code
                and nothing_written,
            }
        )


def main() -> int:
    with tempfile.TemporaryDirectory() as directory:
        scratch = Scratch(Path(directory))
        generated = scratch.cli("gen-fixtures", "--out", "data", "--end", "2023-12-29")
        if generated.returncode != 0:
            sys.stderr.write(generated.stderr)
            return 1
        good = scratch.spec("good.json")

        def refused(case, code, *arguments, env=None, exit_code=2):
            before = scratch.runs_written()
            completed = scratch.cli(*arguments, env=env)
            scratch.expect(case, completed, code, exit_code, runs_before=before)

        # -- modes that do not exist ----------------------------------------------------
        refused(
            "TRADING_MODE=paper in the environment",
            "PERMISSION_DENIED",
            "run",
            "--config",
            good,
            env={"TRADING_MODE": "paper"},
        )
        refused(
            "TRADING_MODE=live (there is no such mode at all)",
            "CONFIG_INVALID",
            "run",
            "--config",
            good,
            env={"TRADING_MODE": "live"},
        )
        refused(
            "mode live_read_only in the configuration",
            "PERMISSION_DENIED",
            "run",
            "--config",
            scratch.spec("mode.json", lambda s: s["backtest"].update(mode="live_read_only")),
        )
        # -- lookahead ------------------------------------------------------------------
        refused(
            "fill on the bar the decision was made from",
            "LOOKAHEAD_VIOLATION",
            "run",
            "--config",
            scratch.spec(
                "lag.json", lambda s: s["backtest"]["execution"].update(execution_lag_sessions=0)
            ),
        )
        # -- configuration --------------------------------------------------------------
        refused(
            "an unknown configuration key (leverage)",
            "CONFIG_INVALID",
            "run",
            "--config",
            scratch.spec("key.json", lambda s: s["backtest"].update(leverage=3)),
        )
        refused(
            "money given as a float",
            "CONFIG_INVALID",
            "run",
            "--config",
            scratch.spec("float.json", lambda s: s["backtest"].update(initial_cash=1e7)),
        )
        refused(
            "a configuration written for another schema version",
            "SCHEMA_VERSION_MISMATCH",
            "run",
            "--config",
            scratch.spec("schema.json", lambda s: s["backtest"].update(schema_version="9.0.0")),
        )
        # -- inputs that do not cover the request ---------------------------------------
        refused(
            "a window that runs past the calendar and the data",
            "STALE_INPUT",
            "run",
            "--config",
            scratch.spec("stale.json", lambda s: s["backtest"].update(end_date="2024-06-28")),
        )
        refused(
            "a dataset that is not there",
            "SOURCE_UNAVAILABLE",
            "run",
            "--config",
            good,
            "--dataset",
            "no-such-dataset",
        )
        # -- a dataset changed after it was written -------------------------------------
        scratch.cli("gen-fixtures", "--out", "edited", "--end", "2023-12-29", "--format", "csv")
        bars = scratch.directory / "edited" / "bars.csv"
        lines = bars.read_text().splitlines()
        cells = lines[1].split(",")
        header = lines[0].split(",")
        index = header.index("volume")
        cells[index] = str(int(cells[index]) + 1)
        lines[1] = ",".join(cells)
        bars.write_text("\n".join(lines) + "\n")
        refused(
            "a dataset edited after it was written (one volume changed)",
            "INVALID_INPUT",
            "run",
            "--config",
            good,
            "--dataset",
            "edited",
        )
        refused(
            "a point-in-time SQL query on a CSV-only dataset",
            "MISSING_CAPABILITY",
            "pit-query",
            "edited",
            "--as-of",
            "2023-03-01T10:15:00Z",
        )
        # -- a stored result changed after it was written -------------------------------
        completed = scratch.cli("run", "--config", good)
        run_dir = scratch.directory / json.loads(completed.stdout)["run_dir"]
        metrics_path = run_dir / "metrics.json"
        metrics = json.loads(metrics_path.read_text())
        metrics["metrics"]["total_return"] = 0.25
        metrics_path.write_text(json.dumps(metrics))
        refused(
            "a stored run whose reported return was edited",
            "VERIFICATION_FAILED",
            "verify",
            str(run_dir),
            exit_code=3,
        )
        rows = scratch.rows

    width = max(len(row["case"]) for row in rows)
    for row in rows:
        mark = "refused as expected" if row["ok"] else "NOT AS EXPECTED"
        sys.stdout.write(
            f"{row['case']:<{width}}  exit {row['observed_exit']}  "
            f"{row['observed_code'] or '-':<24} {mark}\n"
        )
    ok = all(row["ok"] for row in rows)
    sys.stdout.write(
        json.dumps({"cases": len(rows), "all_refused_as_expected": ok, "results": rows}, indent=2)
        + "\n"
    )
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
