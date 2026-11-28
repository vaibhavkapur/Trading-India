"""Offline dependency policy, Go advisory snapshot and repository secret checks."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE = {".git", ".local", ".cache", "out", "__pycache__"}
PATTERNS = [
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}",
    rb"gh[pousr]_[A-Za-z0-9]{36,}",
    rb"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}",
    rb"""(?i)(?:access[_-]?token|api[_-]?key|api[_-]?secret|authorization|password)\s*["']?\s*[:=]\s*["'](?:Bearer )?[A-Za-z0-9._/+\-=]{12,}["']""",
]


def sources(directory):
    for path in directory.iterdir():
        if path.name in EXCLUDE or path.is_symlink():
            continue
        if path.is_dir():
            yield from sources(path)
        elif path.is_file():
            yield path


def main(go):
    failures = []
    modules = subprocess.check_output([go, "list", "-m", "all"], text=True).splitlines()
    if modules != ["trading-india/market-data-aggregator"]:
        failures.append("unreviewed module dependency")
    packages = subprocess.check_output(
        [go, "list", "-deps", "-f", "{{if .Standard}}{{.ImportPath}}{{end}}", "./cmd/aggregator"],
        text=True).splitlines()
    if any(p == "net" or p.startswith("net/") for p in packages):
        failures.append("network transport dependency in fixture executable")
    version = subprocess.check_output([go, "env", "GOVERSION"], text=True).strip()
    db = json.loads((ROOT / "scripts/go-advisories.json").read_text())
    match = re.fullmatch(r"go1\.27\.(\d+)", version)
    if not match:
        failures.append("Go release outside the pinned advisory snapshot series")
    else:
        for item in db["fixes"]:
            if int(match[1]) < int(item["fixed"].split(".")[-1]):
                failures.append(item["id"] + " affects the configured Go release series")
    scans = 0
    for path in sources(ROOT):
        scans += 1
        data = path.read_bytes()
        if path.name == ".env" or any(re.search(pattern, data) for pattern in PATTERNS):
            failures.append("possible secret in " + str(path.relative_to(ROOT)))
    print(json.dumps(dict(snapshot=db["checked"], go=version, third_party_modules=len(modules)-1,
                          files_scanned=scans, failures=failures)))
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
