#!/usr/bin/env python3
"""Browser tests of the workstation on the real fixture stack. Writes reports/ui-e2e.json.

Resets fixture state, starts the stack, runs web/e2e/*.test.mjs with Node's test runner (playwright-core driving the
installed Chrome, headless; no browser is downloaded) and stops the stack. With --frames, key screens are also saved
under .run/ui-frames/ and assembled into docs/screenshots/demo.png by scripts/make_demo.py.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
STACK = [sys.executable, str(ROOT / "scripts" / "stack.py")]


def main() -> int:
    frames = ROOT / ".run" / "ui-frames"
    env = dict(os.environ)
    if "--frames" in sys.argv:
        shutil.rmtree(frames, ignore_errors=True)
        env["IATP_UI_FRAMES"] = str(frames)
    if not (ROOT / "web" / "node_modules" / "playwright-core").exists():
        sys.exit("playwright-core is not installed: run `make setup` (npm ci in web/)")
    subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)
    subprocess.run(STACK + ["reset", "--yes-reset-fixture-data"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(STACK + ["up"], check=True, stdout=subprocess.DEVNULL)
    try:
        cp = subprocess.run(["node", "--test", "--test-reporter=tap", "--test-concurrency=1", "e2e/"], cwd=ROOT / "web", env=env, capture_output=True, text=True, timeout=900)
    finally:
        subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)
    out = cp.stdout
    counts = {k: int(m.group(1)) if (m := re.search(r"^# %s (\d+)" % k, out, re.M)) else 0 for k in ("tests", "pass", "fail", "skipped", "cancelled")}
    names = [(m.group(1) == "ok", m.group(2).strip()) for m in re.finditer(r"^(ok|not ok) \d+ - (.+)$", out, re.M)]
    browser = subprocess.run(["node", "-e", "import('playwright-core').then(async m=>{const b=await m.chromium.launch({channel:'chrome',headless:true});"
                              "console.log(b.version());await b.close()})"], cwd=ROOT / "web", capture_output=True, text=True).stdout.strip()
    report = {"recorded": True, "runner": "node --test + playwright-core (installed Chrome, headless)", "browser": "Chrome " + browser,
              "total": counts["tests"], "passed": counts["pass"], "failed": counts["fail"] + counts["cancelled"], "skipped": counts["skipped"],
              "tests": [{"name": n, "passed": ok} for ok, n in names], "stack": "real fixture stack, reset before the run"}
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "ui-e2e.json").write_text(json.dumps(report, indent=1) + "\n")
    for ok, n in names:
        print("  %s %s" % ("ok  " if ok else "FAIL", n))
    if cp.returncode != 0:
        for block in re.findall(r"^not ok \d+ - .*?\n  \.\.\.$", out, re.M | re.S):
            print(block[:1800])
        print(cp.stderr[-2000:], file=sys.stderr)
    print("ui e2e: %(passed)d passed, %(failed)d failed, %(skipped)d skipped of %(total)d" % report)
    return 0 if cp.returncode == 0 and report["failed"] == 0 and report["total"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
