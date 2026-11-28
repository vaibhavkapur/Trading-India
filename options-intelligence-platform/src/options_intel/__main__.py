import argparse
import json
import os
import sys

from .analytics import analyze
from .domain import ROOT, Fault, load_bundle, require
from .reports import dashboard, report, write_atomic
from .server import serve


def main():
    parser = argparse.ArgumentParser(description="Offline NIFTY option chain")
    parser.add_argument("command", choices=["demo", "report", "serve"])
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        chain = analyze(load_bundle(mode=os.getenv("TRADING_MODE", "fixture")))
        if args.command == "serve":
            require(1 <= args.port <= 65535, "invalid port")
            serve(chain, args.port)
        elif args.command == "demo":
            path = ROOT / "build/dashboard.html"
            write_atomic(path, dashboard(chain))
            print(json.dumps({"dashboard": str(path), **chain["summary"]}, indent=2))
        else:
            path = ROOT / "reports/validation.json"
            write_atomic(path, json.dumps(report(chain), indent=2, allow_nan=False) + "\n")
            print(path)
    except Fault as exc:
        print(json.dumps({"error": exc.code, "message": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
