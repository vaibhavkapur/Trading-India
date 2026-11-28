"""Offline runtime dependency inventory and repository secret scan."""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IGNORE = {"__pycache__", ".git", ".venv", "build", ".ruff_cache"}
PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{24,}"),
    re.compile(
        r"(?i)(?:access_token|api_key|client_secret|password)\s*[:=]\s*[\"'][A-Za-z0-9_./+=-]{12,}[\"']"
    ),
]
# Checked on the minimum interpreter too. Newly introduced runtime imports require review.
STDLIB = set(
    "argparse collections dataclasses datetime decimal hashlib http json math os pathlib platform re sys tempfile time typing urllib uuid".split()
)


def audit():
    failures = []
    manifest = (ROOT / "pyproject.toml").read_text()
    if not re.search(r"(?m)^dependencies = \[\]$", manifest):
        failures.append("runtime manifest changed: review new dependencies before running offline")
    lock = (ROOT / "requirements.lock").read_text().splitlines()
    if any(line.strip() and not line.lstrip().startswith("#") for line in lock):
        failures.append(
            "dependency lock changed: review dependencies and provide an offline advisory inventory"
        )
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if any(part in IGNORE for part in rel.parts) or not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        if any(pattern.search(text) for pattern in PATTERNS):
            failures.append(f"possible credential in {rel}")
        if rel.parts[0] == "src" and p.suffix == ".py":
            for stmt in ast.walk(ast.parse(text)):
                if isinstance(stmt, ast.Import):
                    modules = [alias.name for alias in stmt.names]
                elif isinstance(stmt, ast.ImportFrom) and stmt.level == 0:
                    modules = [stmt.module]
                else:
                    continue
                if any(m.split(".")[0] not in STDLIB for m in modules):
                    failures.append(f"unreviewed runtime dependency in {rel}")
    return failures


if __name__ == "__main__":
    issues = audit()
    print(
        "\n".join(issues)
        if issues
        else "Offline scan passed: standard-library runtime imports and credential patterns checked."
    )
    sys.exit(bool(issues))
