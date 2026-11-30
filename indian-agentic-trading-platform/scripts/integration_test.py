#!/usr/bin/env python3
"""Run adapter integration tests against the real sibling components and record evidence.

For each adapters/<component>/test_adapter.py this runs three required test
classes — ContractTest, ScenarioTest, ErrorPathTest — and writes
reports/integration/<component>.json. The registry derives INTEGRATED from that
file; nothing else can set it. A class with zero tests counts as missing.

usage: integration_test.py [--no-build] [component ...]
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
# Adapter tests reset component state, so they run in their own run directory and never touch the stack's state.
os.environ.setdefault("IATP_RUN_DIR", str(ROOT / ".run" / "itest" / os.environ.get("IATP_SCENARIO", "india-demo-v1")))
os.environ.setdefault("TRADING_INDIA_ROOT", str((ROOT / "..").resolve()))
sys.path.insert(0, str(ROOT / "adapters" / "_lib"))
import adapter_testing  # noqa: E402
import iatp_adapter as lib  # noqa: E402

CLASSES = {"contract": "ContractTest", "scenario": "ScenarioTest", "error_path": "ErrorPathTest"}


def tree_hash(name: str) -> str:
    out = subprocess.run(["git", "-C", str(lib.sibling_root()), "rev-parse", "HEAD:" + name], capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else "unknown"


def call(name: str, op: str, request: dict | None = None, timeout: float = 1800) -> dict:
    cp = subprocess.run([sys.executable, str(ROOT / "adapters" / name / "adapter.py"), op],
                        input=json.dumps(request or {}).encode(), capture_output=True, timeout=timeout)
    try:
        return json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        return {"ok": False, "error": {"code": "INTERNAL", "message": "unparseable adapter output", "native": cp.stderr.decode()[-800:]}}


def run_component(name: str, build: bool) -> dict:
    scenario = lib.Scenario()
    evidence = {"component": name, "tree_hash": tree_hash(name), "scenario_manifest_hash": scenario.manifest_hash,
                "ran_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": lib.mode(),
                "tests": {k: {"status": "missing", "ran": 0} for k in CLASSES}}
    test_file = ROOT / "adapters" / name / "test_adapter.py"
    if not test_file.exists():
        return evidence
    for op in (["build"] if build else []) + ["project"]:
        res = call(name, op)
        if not res.get("ok"):
            detail = "%s failed: %s" % (op, json.dumps(res.get("error"))[:600])
            for k in CLASSES:
                evidence["tests"][k] = {"status": "fail", "ran": 0, "detail": detail}
            return evidence
    mod_name = "test_adapter_" + name.replace("-", "_")
    spec = importlib.util.spec_from_file_location(mod_name, test_file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module  # registered so unittest runs setUpModule / tearDownModule
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # import error is a failure of all three
        for k in CLASSES:
            evidence["tests"][k] = {"status": "fail", "ran": 0, "detail": "import error: %r" % (exc,)}
        return evidence
    for key, cls_name in CLASSES.items():
        cls = getattr(module, cls_name, None)
        if cls is None:
            continue
        if key == "contract":   # every adapter must behave the same inside the coordinator's long-lived workers
            cls.test_serve_worker_matches_one_shot = adapter_testing.serve_worker_matches_one_shot
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(cls)
        stream = io.StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        ran = result.testsRun - len(result.skipped)
        ok = result.wasSuccessful() and ran > 0
        entry = {"status": "pass" if ok else ("missing" if result.testsRun == 0 else "fail"), "ran": ran, "skipped": len(result.skipped)}
        if not ok:
            entry["detail"] = stream.getvalue()[-1500:]
        evidence["tests"][key] = entry
    # Whatever the tests did, leave no component daemon behind.
    if "stop" in json.loads((ROOT / "adapters" / name / "adapter.json").read_text())["ops"]:
        call(name, "stop", timeout=60)
    return evidence


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("components", nargs="*")
    args = ap.parse_args()
    names = args.components or sorted(p.parent.name for p in (ROOT / "adapters").glob("*/test_adapter.py"))
    pids = ROOT / ".run" / "pids"
    if pids.is_dir() and any(pids.glob("*.pid")):
        print("the stack is running (component daemons share the registered ports); run `make down` first", file=sys.stderr)
        return 2
    out_dir = ROOT / "reports" / "integration"
    out_dir.mkdir(parents=True, exist_ok=True)
    failed = 0
    for name in names:
        ev = run_component(name, build=not args.no_build)
        (out_dir / (name + ".json")).write_text(json.dumps(ev, indent=1) + "\n")
        line = "  ".join("%s=%s(%d)" % (k, v["status"], v["ran"]) for k, v in ev["tests"].items())
        good = all(v["status"] == "pass" for v in ev["tests"].values())
        failed += 0 if good else 1
        print("%-36s %s  %s" % (name, "PASS" if good else "FAIL", line))
        if not good:
            for k, v in ev["tests"].items():
                if v.get("detail"):
                    print("    [%s] %s" % (k, v["detail"].strip().replace("\n", "\n    ")[-900:]))
    print("\n%d/%d adapters passed all three required test classes" % (len(names) - failed, len(names)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
