"""Command line entry point: ``report``, ``demo`` and ``serve``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Optional

from cross_broker_risk.adapters.fixture_provider import FixtureInputProvider
from cross_broker_risk.errors import RiskEngineError
from cross_broker_risk.services.config import (
    Settings,
    load_risk_config,
    load_settings,
    load_stress_library,
)
from cross_broker_risk.services.observability import configure_logging
from cross_broker_risk.services.pipeline import RiskEngine
from cross_broker_risk.services.render import render_report


def build_engine(settings: Settings) -> tuple[RiskEngine, FixtureInputProvider]:
    config = load_risk_config(settings.config_path)
    library = load_stress_library(settings.stress_library_path)
    provider = FixtureInputProvider(
        settings.fixture_root,
        config.config.input_bounds.max_input_file_bytes,
        config.config.input_bounds.max_positions_per_snapshot,
    )
    return RiskEngine(config, library), provider


def write_report(report: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"risk_report.{report['scenario_id']}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    engine, provider = build_engine(settings)
    report = engine.run(provider.load(args.scenario))
    path = write_report(report, Path(args.out))
    completeness = report["completeness"]
    print(
        f"{report['scenario_id']}: {completeness['status']} "
        f"({completeness['complete_accounts']}/{completeness['expected_accounts']} accounts "
        f"complete, {len(report['warnings'])} warning(s), "
        f"{len(report['limits']['breaches'])} limit breach(es)) -> {path}"
    )
    return 0


def _cmd_demo(args: argparse.Namespace, settings: Settings) -> int:
    engine, provider = build_engine(settings)
    for index, scenario in enumerate(args.scenarios):
        if index:
            print("\n" + "=" * 100 + "\n")
        print(render_report(engine.run(provider.load(scenario))))
    return 0


def _cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    from cross_broker_risk.services.api import create_app

    uvicorn.run(create_app(settings), host=settings.api_host, port=settings.api_port)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cross-broker-risk",
        description="Consolidated cross-broker portfolio risk (fixture mode, read-only).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    report = commands.add_parser("report", help="write the machine-readable risk report")
    report.add_argument("--scenario", default="baseline")
    report.add_argument("--out", default="reports")
    report.set_defaults(handler=_cmd_report)

    demo = commands.add_parser("demo", help="print a milestone-by-milestone walkthrough")
    demo.add_argument("scenarios", nargs="*", default=["baseline", "degraded"])
    demo.set_defaults(handler=_cmd_demo)

    serve = commands.add_parser("serve", help="run the read-only HTTP API")
    serve.set_defaults(handler=_cmd_serve)

    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        return int(args.handler(args, settings))
    except RiskEngineError as exc:
        print(f"error [{exc.code.value}]: {exc.message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
