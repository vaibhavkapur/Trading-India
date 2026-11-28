"""Offline dependency policy, Go advisory snapshot, and repository secret checks."""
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
    rb"""(?i)(?:kite_access_token|upstox_live_token|dhan_access_token|groww_api_secret)\s*=\s*["']?[A-Za-z0-9._/+\-=]{16,}["']?""",
]


def iter_sources(directory: Path):
    for path in sorted(directory.iterdir()):
        if path.name in EXCLUDE or path.is_symlink():
            continue
        if path.is_dir():
            yield from iter_sources(path)
        elif path.is_file():
            yield path


def main(go_bin: str) -> int:
    failures = []
    modules = subprocess.check_output([go_bin, "list", "-m", "all"], cwd=ROOT, text=True).splitlines()
    if modules != ["trading-india/paper-trading-platform"]:
        failures.append(f"unreviewed third-party module dependency: {modules}")

    version = subprocess.check_output([go_bin, "env", "GOVERSION"], cwd=ROOT, text=True).strip()
    db = json.loads((ROOT / "scripts/go-advisories.json").read_text())
    match = re.fullmatch(r"go1\.(\d+)\.(\d+)", version)
    if not match:
        failures.append(f"unexpected Go version format: {version}")
    else:
        for item in db.get("fixes", []):
            fixed_parts = item["fixed"].split(".")
            if len(fixed_parts) == 3 and int(match[2]) < int(fixed_parts[2]):
                failures.append(f"{item['id']} affects {version} (fixed in {item['fixed']})")

    scanned = 0
    for path in iter_sources(ROOT):
        scanned += 1
        rel = str(path.relative_to(ROOT))
        if path.name == ".env":
            failures.append(f"committed .env file forbidden: {rel}")
            continue
        # Skip test files that intentionally contain synthetic guard test strings
        if rel.startswith("tests/") or rel == "scripts/audit.py":
            continue
        data = path.read_bytes()
        for pat in PATTERNS:
            if re.search(pat, data):
                failures.append(f"possible secret match in {rel}")
                break

    print(json.dumps({
        "snapshot": db["checked"],
        "go": version,
        "third_party_modules": len(modules) - 1,
        "files_scanned": scanned,
        "failures": failures,
    }, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "go"))
