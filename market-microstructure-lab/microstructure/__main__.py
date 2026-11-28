"""Offline research CLI. Stdout carries the report, stderr carries redacted job status."""

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from time import perf_counter_ns

from .analysis import analyze
from .contracts import LabError, require
from .experiment import benchmark, experiment
from .io import load, write_report

ROOT = Path(__file__).resolve().parents[1]


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("analyze", help="Analyze a versioned local snapshot fixture")
    replay.add_argument("input", type=Path)
    replay.add_argument("--require", help="Require a named source capability")
    replay.add_argument(
        "--confirm-private-rights",
        action="store_true",
        help="Attest permission for private local analysis and storage",
    )
    replay.add_argument("--output", type=Path)
    for command in ("experiment", "benchmark"):
        group = commands.add_parser(command)
        group.add_argument("--count", type=int, default=5000)
        group.add_argument("--seed", type=int, default=25)
        group.add_argument("--output", type=Path)
        if command == "experiment":
            group.add_argument("--stride", type=int, default=5)
        else:
            group.add_argument("--runs", type=int, default=3)
    return parser.parse_args()


def main():
    args = arguments()
    started = perf_counter_ns()
    status = {"job_id": uuid.uuid4().hex, "operation": args.command, "jobs": 1}
    try:
        mode = os.environ.get("TRADING_MODE", "fixture")
        require(mode in ("fixture", "private_read_only"), "mode", "PERMISSION_DENIED")
        if mode == "private_read_only":
            require(
                args.command == "analyze" and args.confirm_private_rights and args.output,
                "private_rights_and_output",
                "PERMISSION_DENIED",
            )
            for path in (args.input, args.output):
                require(
                    not path.resolve().is_relative_to(ROOT), "private_path", "PERMISSION_DENIED"
                )
        if args.command == "analyze":
            require(
                args.output is None or args.output.resolve() != args.input.resolve(),
                "output_equals_input",
            )
            report = analyze(load(args.input), mode, args.require)
            summary = report["summary"]
            status.update(
                snapshots=summary["input_snapshots"],
                usable_spreads=summary["spread_paise"]["count"],
                quality_counts=summary["quality_counts"],
            )
        elif args.command == "experiment":
            report = experiment(args.count, args.seed, args.stride)
        else:
            report = benchmark(args.count, args.seed, args.runs)
        if args.output is None:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            write_report(args.output, report)
        status["status"] = "succeeded"
        return 0
    except LabError as error:
        status.update(status="failed", error_code=error.code, field=error.field)
        return 2
    except KeyboardInterrupt:
        status["status"] = "cancelled"
        return 130
    finally:
        status["duration_ns"] = perf_counter_ns() - started
        print(json.dumps(status, sort_keys=True), file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
