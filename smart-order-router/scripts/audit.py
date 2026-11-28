"""Offline dependency policy, static security checks, and secret scanning for smart-order-router."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE = {".git", ".local", ".cache", "out", "__pycache__"}
SECRET_PATTERNS = [
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}",
    rb"gh[pousr]_[A-Za-z0-9]{36,}",
    rb"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}",
    rb"""(?i)(?:access[_-]?token|api[_-]?key|api[_-]?secret|authorization|password)\s*["']?\s*[:=]\s*["'](?:Bearer )?[A-Za-z0-9._/+\-=]{12,}["']""",
]
LIVE_HOST_PATTERNS = [
    rb"api\.kite\.trade",
    rb"api\.upstox\.com/v2/order",
    rb"api\.dhan\.co/v2/orders",
    rb"api\.groww\.in/v1/order",
]


def iter_files(directory: Path):
    for path in sorted(directory.iterdir()):
        if path.name in EXCLUDE or path.is_symlink():
            continue
        if path.is_dir():
            yield from iter_files(path)
        elif path.is_file():
            yield path


def main(go_bin: str) -> int:
    failures = []

    modules = subprocess.check_output([go_bin, "list", "-m", "all"], cwd=ROOT, text=True).splitlines()
    if modules != ["trading-india/smart-order-router"]:
        failures.append(f"unexpected external module dependencies: {modules}")

    # Verify core domain/router/scoring/eligibility/market/fees packages have zero net/http imports.
    core_pkgs = [
        "./internal/domain",
        "./internal/eligibility",
        "./internal/fees",
        "./internal/market",
        "./internal/scoring",
        "./internal/router",
        "./internal/replay",
        "./internal/gateway",
        "./internal/store",
    ]
    deps = subprocess.check_output(
        [go_bin, "list", "-deps", "-f", "{{if .Standard}}{{.ImportPath}}{{end}}"] + core_pkgs,
        cwd=ROOT,
        text=True,
    ).splitlines()
    net_deps = sorted({d for d in deps if d == "net" or d.startswith("net/")})
    if net_deps:
        failures.append(f"network transport dependency found in offline core packages: {net_deps}")

    go_version = subprocess.check_output([go_bin, "env", "GOVERSION"], cwd=ROOT, text=True).strip()

    scanned = 0
    for path in iter_files(ROOT):
        scanned += 1
        rel = str(path.relative_to(ROOT))
        if path.name == ".env":
            failures.append(f"forbidden .env file present: {rel}")
            continue
        data = path.read_bytes()
        for pat in SECRET_PATTERNS:
            if re.search(pat, data):
                failures.append(f"potential secret detected in {rel}")
        if path.suffix == ".go":
            for pat in LIVE_HOST_PATTERNS:
                if re.search(pat, data):
                    failures.append(f"live broker order endpoint referenced in Go source: {rel}")

    result = {
        "go_version": go_version,
        "third_party_modules": len(modules) - 1,
        "core_network_deps": net_deps,
        "files_scanned": scanned,
        "failures": failures,
    }
    print(json.dumps(result, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    go_executable = sys.argv[1] if len(sys.argv) > 1 else "go"
    sys.exit(main(go_executable))
