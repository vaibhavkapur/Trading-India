"""Offline dependency policy, Go advisory snapshot, and repository secret checks."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE = {".git", ".cache", "build", "out", "reports", "__pycache__", "node_modules"}
PATTERNS = [
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}",
    rb"gh[pousr]_[A-Za-z0-9]{36,}",
    rb"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}",
    rb"""(?i)(?:access[_-]?token|api[_-]?key|api[_-]?secret|authorization|password)\s*["']?\s*[:=]\s*["'](?:Bearer )?[A-Za-z0-9._/+\-=]{16,}["']""",
]
LIVE_HOST_PATTERNS = [
    rb"https://api\.kite\.trade",
    rb"https://api\.groww\.in",
    rb"https://api\.dhan\.co",
]


def walk_files(directory: Path):
    for path in directory.iterdir():
        if path.name in EXCLUDE or path.is_symlink():
            continue
        if path.is_dir():
            yield from walk_files(path)
        elif path.is_file():
            yield path


def main(go_bin: str) -> int:
    failures = []
    modules = subprocess.check_output([go_bin, "list", "-m", "all"], cwd=ROOT, text=True).splitlines()
    if modules != ["trading-india/trading-terminal"]:
        failures.append(f"unexpected third-party Go modules: {modules}")

    version = subprocess.check_output([go_bin, "env", "GOVERSION"], cwd=ROOT, text=True).strip()
    advisory_db = json.loads((ROOT / "scripts/go-advisories.json").read_text())
    match = re.fullmatch(r"go1\.(\d+)\.(\d+)", version)
    if not match:
        failures.append(f"unrecognized Go version format: {version}")
    else:
        minor, patch = int(match[1]), int(match[2])
        for item in advisory_db["fixes"]:
            f_minor, f_patch = (int(x) for x in item["fixed"].split(".")[1:3])
            if minor == f_minor and patch < f_patch:
                failures.append(f"{item['id']} affects {version} (fixed in {item['fixed']})")

    files_scanned = 0
    for path in walk_files(ROOT):
        files_scanned += 1
        rel = str(path.relative_to(ROOT))
        if path.name == ".env":
            failures.append(f"committed .env file forbidden: {rel}")
            continue
        # Skip third-party vendored React bundle and this audit script's own regex patterns.
        if rel.startswith("web/vendor/") or rel == "scripts/audit.py":
            continue
        data = path.read_bytes()
        for pat in PATTERNS:
            if re.search(pat, data):
                failures.append(f"possible secret match in {rel}")
        if rel.startswith("internal/") or rel.startswith("cmd/") or rel.startswith("web/"):
            for hpat in LIVE_HOST_PATTERNS:
                if re.search(hpat, data):
                    failures.append(f"prohibited live broker API host reference in {rel}")

    summary = {
        "snapshot": advisory_db["checked"],
        "go": version,
        "third_party_go_modules": len(modules) - 1,
        "files_scanned": files_scanned,
        "failures": failures,
    }
    print(json.dumps(summary))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "go"))
