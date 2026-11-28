"""Audit the empty runtime lock, imported modules, pinned tool release and secret patterns."""

import ast
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Explicit for compatibility with Python 3.9, which predates sys.stdlib_module_names.
STDLIB = set(
    "argparse ast collections dataclasses datetime decimal functools hashlib itertools json math os pathlib platform random re statistics sys tempfile time typing uuid __future__".split()
)
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"),
    re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}"),
    re.compile(r"(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]{28,}"),
    re.compile(
        r"""(?im)^\s*["']?(?:access_token|api_key|api_secret|password|authorization)["']?\s*[:=]\s*["']?[A-Za-z0-9/+._=-]{12,}"""
    ),
)


def scan():
    errors = []
    lock = (ROOT / "requirements.lock").read_text().splitlines()
    if any(line.strip() and not line.lstrip().startswith("#") for line in lock):
        errors.append("runtime dependency requires review")
    if not re.search(r"^dependencies = \[\]$", (ROOT / "pyproject.toml").read_text(), re.M):
        errors.append("runtime manifest differs from audited lock")
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                modules = [name.name for name in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module]
            else:
                continue
            if any(m.split(".")[0] not in STDLIB for m in modules):
                errors.append(f"unreviewed runtime import in {path.name}")
    snapshot = json.loads((ROOT / "config/tool-audit.v1.json").read_text())
    tools = (ROOT / "requirements-tools.lock").read_text()
    if tools.split()[0] != snapshot["release"] or snapshot["vulnerability_ids"]:
        errors.append("tool lock differs from reviewed release or has an advisory")
    skipped = {".git", ".venv", ".local", ".ruff_cache", "__pycache__", "build"}
    for directory, folders, files in os.walk(ROOT):
        folders[:] = [name for name in folders if name not in skipped]
        for name in files:
            path = Path(directory) / name
            if path.is_symlink():
                continue
            try:
                contents = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                errors.append(f"unreviewed binary in {path.relative_to(ROOT)}")
                continue
            if any(pattern.search(contents) for pattern in SECRET_PATTERNS):
                errors.append(f"credential pattern in {path.relative_to(ROOT)}")
    return errors


if __name__ == "__main__":
    issues = scan()
    print(json.dumps({"scan": "offline", "issues": issues}))
    raise SystemExit(bool(issues))
