"""Run inside the component's environment: dump a run directory's parquet tables as JSON (integers and strings only).

usage: python ebp_tables.py <run_dir>
"""
import json
import pathlib
import sys

import polars as pl

TABLES = ("equity", "fills", "corporate_actions", "delistings", "rejections")


def main() -> int:
    run_dir = pathlib.Path(sys.argv[1])
    out = {}
    for name in TABLES:
        frame = pl.read_parquet(run_dir / "tables" / (name + ".parquet"))
        out[name] = frame.to_dicts()
    sys.stdout.write(json.dumps(out, default=str, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
