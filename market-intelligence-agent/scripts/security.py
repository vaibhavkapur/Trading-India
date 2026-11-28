"""Audit the empty runtime lock and scan distributable text for credential patterns."""

import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Explicit Python 3.9-compatible allowlist. Review new library and transport capabilities here.
STDLIB = set(
    "__future__ argparse collections contextlib dataclasses datetime email hashlib json os pathlib re sqlite3 sys time unicodedata xml zoneinfo".split()
)
EXCLUDED = {".venv", ".git", "__pycache__", "build", ".ruff_cache"}
SIGNATURES = [
    re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bgh[pousr]_[a-zA-Z0-9]{32,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b"),
    re.compile(r"""(?i)\b(?:password|api_key|access_token|client_secret)\s*[:=]\s*["'][^"'\s]{8,}["']"""),
]


def issues():
    lock = (ROOT / "requirements.lock").read_text()
    if any(line.strip() and not line.lstrip().startswith("#") for line in lock.splitlines()):
        yield "requirements.lock: runtime dependency requires offline advisory review"
    manifest = (ROOT / "pyproject.toml").read_text()
    if not re.search(r"(?m)^dependencies = \[\]$", manifest) or manifest.count("dependencies =") != 1:
        yield "pyproject.toml: runtime dependencies differ from the audited empty lock"
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            else:
                continue
            if any(n.split(".")[0] not in STDLIB for n in names):
                yield f"{path.name}:{node.lineno}: unreviewed dependency"
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in EXCLUDED]
        for name in files:
            path = Path(folder, name)
            if path.is_symlink():
                yield f"{path.relative_to(ROOT)}: unexpected symlink"
                continue
            try:
                body = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                yield f"{path.relative_to(ROOT)}: unexpected binary"
                continue
            if any(pattern.search(body) for pattern in SIGNATURES):
                yield f"{path.relative_to(ROOT)}: suspected credential"


if __name__ == "__main__":
    problems = list(issues())
    if problems:
        sys.exit("\n".join(problems))
    print("Runtime lock and imports verified; project credential scan passed.")
