"""Runs the component's own library over a bundle file. One JSON payload on stdin, one JSON line on stdout."""
import json
import sys
from pathlib import Path

from options_intel.analytics import analyze
from options_intel.domain import Fault, load_bundle


def main():
    p = json.load(sys.stdin)
    try:
        print(json.dumps({"ok": True, "native": analyze(load_bundle(Path(p["bundle"]), p.get("mode", "fixture")))}))
    except Fault as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": str(exc)}}))


main()
