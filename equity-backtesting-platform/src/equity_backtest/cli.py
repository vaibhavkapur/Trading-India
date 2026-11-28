"""Command line.

Every command prints one JSON document on stdout and logs JSON lines on stderr. A
failure prints ``{"error": {"code", "message", "details"}}`` on stderr and exits with a
non-zero status:

    0  success
    1  an unexpected internal error
    2  a refused request: invalid input, missing capability, stale input, permission
       denied, unavailable source
    3  a verification that ran and did not pass
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.dataset_io import load_dataset, write_dataset
from .adapters.pit_store import PitStore
from .adapters.synthetic import SyntheticSpec, generate_dataset
from .app import execute_run, execute_walk_forward, verify_run
from .domain.timeutil import fmt_ts, parse_date, parse_ts
from .errors import BacktestError, ErrorCode
from .services.config import RunSpec, load_run_spec, mode_from_environment
from .services.observability import LEVELS, JobStatus, JsonLogger, log_level_from_environment

EXIT_OK, EXIT_INTERNAL, EXIT_REFUSED, EXIT_NOT_VERIFIED = 0, 1, 2, 3
DEFAULT_RUNS_DIR = "runs"


def _print(document: Any) -> None:
    sys.stdout.write(json.dumps(document, indent=2, sort_keys=True, default=str) + "\n")


def _runs_dir(args: argparse.Namespace) -> Path:
    return Path(args.out or os.environ.get("EBP_RUNS_DIR") or DEFAULT_RUNS_DIR)


def _load_spec(args: argparse.Namespace) -> tuple[RunSpec, Path]:
    """The run spec, and the dataset directory it points at.

    A relative dataset path in a configuration file is relative to that file, so a
    configuration means the same thing whatever directory it is run from.
    """
    config_path = Path(args.config)
    spec = load_run_spec(config_path)
    if getattr(args, "seed", None) is not None:
        spec = replace(spec, backtest=replace(spec.backtest, seed=args.seed))
    if getattr(args, "dataset", None):
        return spec, Path(args.dataset)
    dataset = Path(spec.dataset)
    if not dataset.is_absolute():
        # Tidy "configs/../data" into "data" without making the path absolute.
        dataset = Path(os.path.normpath(config_path.parent / dataset))
    return spec, dataset


# -- commands -----------------------------------------------------------------------


def cmd_gen_fixtures(args: argparse.Namespace, logger: JsonLogger) -> int:
    spec = SyntheticSpec(
        seed=args.seed,
        start=parse_date(args.start, "--start"),
        end=parse_date(args.end, "--end"),
        instruments=args.instruments,
        events=not args.no_events,
    )
    dataset = generate_dataset(spec)
    directory = write_dataset(dataset, args.out, bars_format=args.format)
    logger.event("fixtures_written", {"directory": str(directory), **dataset.summary()})
    _print({"directory": str(directory), "spec": spec.to_dict(), "dataset": dataset.summary()})
    return EXIT_OK


def cmd_validate(args: argparse.Namespace, logger: JsonLogger) -> int:
    dataset = load_dataset(args.dataset)
    document: dict[str, Any] = {
        "valid": True,
        "dataset": dataset.summary(),
        "coverage": dict(dataset.diagnostics),
        "calendar": {
            "calendar_id": dataset.calendar.calendar_id,
            "version": dataset.calendar.version,
            "source": dataset.calendar.source,
            "valid_from": dataset.calendar.valid_from.isoformat(),
            "valid_to": dataset.calendar.valid_to.isoformat(),
            "holidays": len(dataset.calendar.holidays),
        },
    }
    if (Path(args.dataset) / "bars.parquet").exists():
        with PitStore(args.dataset) as store:
            document["publication_lag"] = store.publication_lag()
            document["revised_bars"] = store.revised_bars()
    logger.event("dataset_validated", dataset.summary())
    _print(document)
    return EXIT_OK


def cmd_run(args: argparse.Namespace, logger: JsonLogger) -> int:
    spec, dataset_dir = _load_spec(args)
    out = _runs_dir(args)
    status = JobStatus(out / "status" / "run.json", "run", logger.correlation_id)
    try:
        dataset = load_dataset(dataset_dir)
        result, run_dir = execute_run(
            dataset, spec.backtest, out, dataset_path=str(dataset_dir), logger=logger
        )
    except BaseException as exc:
        status.fail(exc)
        raise
    summary = {
        "run_id": result.run_id,
        "run_dir": str(run_dir),
        "result_hash": result.result_hash,
        "sessions": result.metrics["sessions"],
        "fills": result.metrics["fills"],
        "final_equity_e4": result.metrics["final_equity_e4"],
        "total_return": result.metrics["total_return"],
        "reconciled": result.reconciliation["reconciled"],
    }
    status.succeed(summary)
    _print({**summary, "report": str(run_dir / "report.md"), "simulated": True})
    return EXIT_OK


def cmd_walk_forward(args: argparse.Namespace, logger: JsonLogger) -> int:
    spec, dataset_dir = _load_spec(args)
    if spec.walk_forward is None:
        raise BacktestError(
            ErrorCode.CONFIG_INVALID,
            "the configuration has no 'walk_forward' section",
            config=str(args.config),
        )
    out = _runs_dir(args)
    status = JobStatus(out / "status" / "walk-forward.json", "walk-forward", logger.correlation_id)
    try:
        dataset = load_dataset(dataset_dir)
        report, directory = execute_walk_forward(
            dataset, spec.backtest, spec.walk_forward, out, logger=logger
        )
    except BaseException as exc:
        status.fail(exc)
        raise
    summary = {
        "directory": str(directory),
        "result_hash": report["result_hash"],
        **report["aggregate"],
    }
    status.succeed(summary)
    _print({**summary, "simulated": True})
    return EXIT_OK


def cmd_verify(args: argparse.Namespace, logger: JsonLogger) -> int:
    report = verify_run(args.run_dir, args.dataset, logger=logger)
    _print(report)
    if report["verified"]:
        return EXIT_OK
    failed = [item["check"] for item in report["checks"] if not item["ok"]]
    _error(
        BacktestError(
            ErrorCode.VERIFICATION_FAILED,
            "the stored run does not match a fresh run of its manifest",
            run_id=report["run_id"],
            failed_checks=failed,
        )
    )
    return EXIT_NOT_VERIFIED


def cmd_pit_query(args: argparse.Namespace, logger: JsonLogger) -> int:
    as_of = parse_ts(args.as_of, "--as-of")
    with PitStore(args.dataset) as store:
        rows = store.bars_as_of(
            as_of,
            instrument_ids=args.instrument or None,
            start=parse_date(args.start, "--start") if args.start else None,
            end=parse_date(args.end, "--end") if args.end else None,
        )
    total = len(rows)
    if args.limit is not None:
        rows = rows[-args.limit :] if args.limit else []
    for row in rows:
        row["session_date"] = row["session_date"].isoformat()
        row["as_of"] = fmt_ts(row["as_of"])
        row["available_at"] = fmt_ts(row["available_at"])
    logger.event("pit_query", {"as_of": fmt_ts(as_of), "rows": total})
    _print(
        {"as_of": fmt_ts(as_of), "rows_matched": total, "rows_returned": len(rows), "bars": rows}
    )
    return EXIT_OK


def cmd_show(args: argparse.Namespace, logger: JsonLogger) -> int:
    path = Path(args.run_dir) / "report.md"
    try:
        sys.stdout.write(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BacktestError(
            ErrorCode.SOURCE_UNAVAILABLE,
            f"cannot read {path}: {exc.strerror or exc}",
            path=str(path),
        ) from exc
    return EXIT_OK


# -- wiring -------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="equity_backtest",
        description="Point-in-time backtesting for Indian cash equities, on fixtures. "
        "All results are simulated; nothing here places an order.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--log-level",
        choices=sorted(LEVELS, key=LEVELS.get),
        default=None,
        help="default: EBP_LOG_LEVEL, or WARNING",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    gen = commands.add_parser("gen-fixtures", help="write a seeded synthetic dataset")
    gen.add_argument("--out", required=True)
    gen.add_argument("--seed", type=int, default=7)
    gen.add_argument("--start", default="2023-01-02")
    gen.add_argument("--end", default="2024-12-31")
    gen.add_argument("--instruments", type=int, default=8)
    gen.add_argument("--no-events", action="store_true", help="no corporate actions or gaps")
    gen.add_argument("--format", choices=("parquet", "csv"), default="parquet")
    gen.set_defaults(handler=cmd_gen_fixtures)

    validate = commands.add_parser("validate", help="load a dataset and report on it")
    validate.add_argument("dataset")
    validate.set_defaults(handler=cmd_validate)

    for name, handler, text in (
        ("run", cmd_run, "run one backtest and write its run directory"),
        ("walk-forward", cmd_walk_forward, "run the walk-forward evaluation in a config"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--config", required=True)
        command.add_argument("--dataset", help="override the dataset directory in the config")
        command.add_argument("--out", help="default: EBP_RUNS_DIR, or ./runs")
        command.add_argument("--seed", type=int, help="override the seed in the config")
        command.set_defaults(handler=handler)

    verify = commands.add_parser("verify", help="re-run a stored run and compare hashes")
    verify.add_argument("run_dir")
    verify.add_argument("--dataset", help="default: the path recorded with the run")
    verify.set_defaults(handler=cmd_verify)

    pit = commands.add_parser("pit-query", help="bars as they were known at an instant")
    pit.add_argument("dataset")
    pit.add_argument(
        "--as-of", required=True, help="timestamp with offset, e.g. 2023-06-01T10:15:00Z"
    )
    pit.add_argument("--instrument", action="append")
    pit.add_argument("--start")
    pit.add_argument("--end")
    pit.add_argument("--limit", type=int, help="only the last N rows")
    pit.set_defaults(handler=cmd_pit_query)

    show = commands.add_parser("show", help="print a stored run's report")
    show.add_argument("run_dir")
    show.set_defaults(handler=cmd_show)
    return parser


def _error(exc: BacktestError) -> None:
    sys.stderr.write(json.dumps({"error": exc.to_dict()}, sort_keys=True, default=str) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logger = JsonLogger(level=args.log_level or log_level_from_environment())
    try:
        # Fail closed before doing anything: only fixture mode exists.
        mode_from_environment()
        logger.event("command_started", {"command": args.command})
        code = args.handler(args, logger)
        logger.event("command_finished", {"command": args.command, "exit_code": code})
        return code
    except BacktestError as exc:
        logger.error("command_failed", exc)
        _error(exc)
        return EXIT_REFUSED
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # the last resort: report without leaking a payload
        logger.error("command_failed", exc)
        sys.stderr.write(
            json.dumps(
                {
                    "error": {
                        "code": "INTERNAL",
                        "message": f"unexpected {type(exc).__name__}; set EBP_DEBUG=1 for the "
                        "traceback",
                        "details": {},
                    }
                }
            )
            + "\n"
        )
        if os.environ.get("EBP_DEBUG") == "1":
            raise
        return EXIT_INTERNAL
