"""Offline supply chain, source-capability and credential checks for this fixture tool."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

go = sys.argv[1]


def run(*args):
    return subprocess.check_output([go, *args], text=True).strip()


def version(text):
    return tuple(int(n) for n in text.removeprefix("go").split("-")[0].split("."))


def check(condition, message):
    if not condition:
        raise SystemExit(message)


runtime = version(run("env", "GOVERSION"))
check(runtime == (1, 27, 4), "Go version differs from audited toolchain")
check(run("list", "-m", "all") == "trading-india/nse-bse-price-monitor",
      "unexpected module in dependency graph")
# Audit the actual command graph. Replay has no network, FFI or subprocess adapter.
imports = set(run("list", "-deps", "./cmd/monitor").splitlines())
check(not imports.intersection({"net", "net/http", "os/exec", "runtime/cgo"}),
      "unexpected application capability")

advisories = json.loads(Path("security/go-advisories.json").read_text())
for name in ("stdlib", "toolchain"):
    for entry in advisories["modules"][name]:
        fixed = entry["fixed"]
        check(fixed and runtime >= version(fixed), f"{name}: review {entry['id']}")

rules = [
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    r"\b(?:gh[pousr]_|github_pat_|sk-[a-zA-Z0-9_-]{5})[a-zA-Z0-9_]{20,}",
    r"(?i)(?:api[_-]?key|access[_-]?token|password|client[_-]?secret)[\"']?\s*[:=]\s*[\"']?[a-zA-Z0-9_+./=-]{12,}",
]
for root, dirs, files in os.walk("."):
    dirs[:] = [d for d in dirs if d not in {".cache", ".git", "out", "__pycache__"}]
    for name in files:
        p = Path(root, name)
        data = p.read_bytes().decode("utf-8", errors="ignore")
        check(not any(re.search(rule, data) for rule in rules),
              f"possible credential in {p} (value suppressed)")
print(f"Offline scan passed: {len(imports)} packages, stdlib/toolchain advisory snapshot "
      f"{advisories['retrieved']}, credential patterns and application capabilities checked.")
