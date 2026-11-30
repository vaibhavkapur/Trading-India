#!/usr/bin/env python3
"""Run the end-to-end suite against a freshly reset fixture stack: reset -> up -> tests -> down.

Writes reports/e2e.json with the per-test outcome (passed, failed, skipped are counted separately).
  --keep-up   leave the stack running afterwards
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
STACK = [sys.executable, str(ROOT / "scripts" / "stack.py")]


def main() -> int:
    keep = "--keep-up" in sys.argv
    subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)
    subprocess.run(STACK + ["reset", "--yes-reset-fixture-data"], check=True)
    subprocess.run(STACK + ["up"], check=True)
    try:
        spec = importlib.util.spec_from_file_location("test_e2e", ROOT / "tests" / "e2e" / "test_e2e.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["test_e2e"] = module
        spec.loader.exec_module(module)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        failed = [t.id().split(".")[-1] for t, _ in result.failures + result.errors]
        skipped = [{"test": t.id().split(".")[-1], "reason": r} for t, r in result.skipped]
        scenario = json.loads((ROOT / "fixtures" / "scenarios" / "india-demo-v1" / "manifest.json").read_text())
        report = {"total": result.testsRun, "passed": result.testsRun - len(failed) - len(skipped), "failed": len(failed), "skipped": len(skipped),
                  "failed_tests": failed, "skipped_tests": skipped, "mode": "fixture", "scenario_manifest_hash": scenario["manifest_hash"],
                  "seed": scenario["seed"], "ran_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "stack": "real components (30 adapters), PostgreSQL, coordinator, worker, orchestrator, BFF"}
        (ROOT / "reports").mkdir(exist_ok=True)
        (ROOT / "reports" / "e2e.json").write_text(json.dumps(report, indent=1) + "\n")
        return 0 if result.wasSuccessful() else 1
    finally:
        if not keep:
            subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    sys.exit(main())
