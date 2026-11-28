"""Daily publication, historical replay and scheduler entry points."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from .brief import render, run
from .domain import IST, UTC, BriefError, instant, require, stamp
from .fixtures import Registry
from .store import connect, status

ROOT = Path(__file__).resolve().parents[2]


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", type=Path, default=ROOT / "config/sources.v1.json")
    cli.add_argument("--feeds", type=Path, default=ROOT / "fixtures/feeds")
    cli.add_argument(
        "--db", type=Path, default=Path(os.environ.get("BRIEF_DB", ROOT / "build/briefs.sqlite3"))
    )
    commands = cli.add_subparsers(dest="command", required=True)
    brief = commands.add_parser("brief", help="produce a dated brief at an explicit cutoff")
    brief.add_argument("--as-of", type=instant, required=True)
    replay = commands.add_parser("replay", help="replay daily cutoffs over inclusive IST dates")
    replay.add_argument("--from", dest="first", type=date.fromisoformat, required=True)
    replay.add_argument("--through", type=date.fromisoformat, required=True)
    for cmd in (brief, replay):
        cmd.add_argument("--snapshot", help="replay an archived snapshot ID from this database")
    tick = commands.add_parser("tick", help="publish today's edition when its IST cutoff is due")
    tick.add_argument("--now", type=instant, help="inject the scheduler clock")
    for cmd in (brief, replay, tick):
        cmd.add_argument("--watch", action="append", default=[], metavar="INSTRUMENT")
        cmd.add_argument("--format", choices=("text", "json"), default="json")
    commands.add_parser("status")
    return cli


def execute(args):
    reg = Registry.load(args.config, os.environ.get("TRADING_MODE", "fixture"))
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(args.db)) as db:
        if args.command == "status":
            print(json.dumps(status(db), indent=2))
            return
        if args.command == "brief":
            cutoffs = [args.as_of]
        elif args.command == "tick":
            now = args.now or datetime.now(UTC)
            cutoff = datetime.combine(now.astimezone(IST).date(), reg.cutoff, IST)
            if now < cutoff:
                print(json.dumps({"schema_version": 1, "status": "not_due", "next_cutoff": stamp(cutoff)}))
                return
            cutoffs = [cutoff]
        else:
            span = (args.through - args.first).days
            require(0 <= span < 366, "replay_range")
            cutoffs = [
                datetime.combine(args.first + timedelta(days=i), reg.cutoff, IST) for i in range(span + 1)
            ]
        for cutoff in cutoffs:
            brief, job = run(db, reg, args.feeds, cutoff, args.watch, getattr(args, "snapshot", None))
            print(json.dumps(job, sort_keys=True), file=sys.stderr)
            print(
                json.dumps(brief, sort_keys=True, ensure_ascii=False)
                if args.format == "json"
                else render(brief)
            )


def main():
    try:
        execute(parser().parse_args())
    except (BriefError, sqlite3.Error, OSError) as error:
        code, field = (
            (error.code, error.field)
            if isinstance(error, BriefError)
            else ("source_unavailable", "local_storage")
        )
        print(json.dumps({"outcome": "failed", "code": code, "field": field}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
