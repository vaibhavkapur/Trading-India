import argparse
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import duckdb

from .domain import Fault
from .inputs import read
from .report import evaluate


def publish(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        try:
            json.dump(data, out, indent=2, sort_keys=True, allow_nan=False)
            out.write("\n")
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(
        description="Replay synthetic expired options, amounts in INR paise."
    )
    parser.add_argument("--market", type=Path, default=Path("fixtures/market.v1.json"))
    parser.add_argument("--config", type=Path, default=Path("examples/spread.v1.json"))
    parser.add_argument("--output", type=Path, default=Path("build/report.json"))
    parser.add_argument("--cache", type=Path, default=Path("build/snapshots"))
    args = parser.parse_args()
    start = time.monotonic()
    status = {"job_id": uuid.uuid4().hex, "mode": "fixture", "jobs": 1}
    try:
        if os.environ.get("TRADING_MODE", "fixture") != "fixture":
            raise Fault("PERMISSION_DENIED", "only fixture mode is enabled")
        report = evaluate(read(args.market), read(args.config), args.cache)
        publish(args.output, report)
        status.update(
            status="success",
            run_id=report["run_id"],
            metrics={k: v["entry_counts"] for k, v in report["metrics"].items()},
        )
    except (Fault, duckdb.Error, OSError) as exc:
        status.update(
            status="failed",
            code=exc.code if isinstance(exc, Fault) else "SOURCE_UNAVAILABLE",
            detail=str(exc) if isinstance(exc, Fault) else "snapshot or output unavailable",
        )
    status["duration_ms"] = round((time.monotonic() - start) * 1000, 2)
    print(json.dumps(status, sort_keys=True), file=sys.stderr)
    return int(status["status"] != "success")


if __name__ == "__main__":
    raise SystemExit(main())
