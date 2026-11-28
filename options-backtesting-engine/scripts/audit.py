"""Offline checks against release-specific PyPI advisory evidence, lock and source tree."""

import ast
import json
import re
import sys
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "__pycache__", ".ruff_cache", "build"}
PATTERNS = [
    re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    re.compile(rb"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(
        rb'(?i)(?:access_token|api_key|secret_key|password)\s*[:=]\s*["\'][A-Za-z0-9_./+=-]{12,}'
    ),
]


def files(root):
    for entry in root.iterdir():
        if entry.is_symlink() or entry.name in SKIP:
            continue
        if entry.is_dir():
            yield from files(entry)
        else:
            yield entry


def main():
    snapshot = json.loads((ROOT / "ci/advisories.json").read_text())
    packages = snapshot["packages"]
    locked = {}
    errors = []
    for line in (ROOT / "requirements.lock").read_text().splitlines():
        pin, *hashes = line.split()
        name, release = pin.split("==")
        if not hashes or not all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", h) for h in hashes):
            errors.append("unhashed release: " + name)
        locked[name] = release
    if locked != {k: v["version"] for k, v in packages.items()}:
        errors.append("advisory evidence missing or lock drift")
    for name, release in locked.items():
        if version(name) != release or packages.get(name, {}).get("vulnerabilities"):
            errors.append("version drift or published advisory: " + name)
    scanned = 0
    for path in files(ROOT):
        data = path.read_bytes()
        if any(p.search(data) for p in PATTERNS):
            errors.append("credential pattern in " + str(path.relative_to(ROOT)))
        scanned += 1
    # Keep fixture execution independent of network clients and subprocess transports.
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [n.name for n in node.names]
                )
                if any(
                    n.split(".")[0] in {"socket", "requests", "http", "urllib", "subprocess"}
                    for n in names
                ):
                    errors.append("unexpected transport in " + path.name)
    print(
        json.dumps(
            {
                "advisories_as_of": snapshot["checked_on"],
                "releases": locked,
                "files_scanned": scanned,
                "findings": errors,
            },
            sort_keys=True,
        )
    )
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
