"""Enforce the empty runtime dependency lock and check repository text for secret patterns."""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Explicit audited imports for the lab runtime, including Python 3.9 support.
STDLIB = set(
    "argparse collections dataclasses datetime decimal enum hashlib json os pathlib platform "
    "random re statistics sys tempfile time typing uuid".split()
)
SKIP = {".git", ".venv", "build", "__pycache__", ".ruff_cache"}
SECRETS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-(?:proj-)?)[A-Za-z0-9_-]{24,}"),
    re.compile(
        r"""(?im)^\s*(?:api_key|access_token|client_secret|password)\s*[:=]\s*["']?[\w+/=-]{8,}"""
    ),
)


def scan():
    errors = []
    for line in (ROOT / "requirements.lock").read_text().splitlines():
        if line.partition("#")[0].strip():
            errors.append("dependency lock contains an unreviewed runtime package")
    for path in ROOT.rglob("*"):
        relative = path.relative_to(ROOT)
        if SKIP.intersection(relative.parts) or not path.is_file():
            continue
        if path.is_symlink():
            errors.append(f"unexpected symlink: {relative}")
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"unreviewed binary: {relative}")
            continue
        if any(pattern.search(content) for pattern in SECRETS):
            errors.append(f"potential credential: {relative}")
        if relative.parts[0] == "microstructure" and path.suffix == ".py":
            for node in ast.walk(ast.parse(content)):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module]
                if any(name.split(".")[0] not in STDLIB for name in names):
                    errors.append(f"undeclared runtime import: {relative}:{node.lineno}")
    if errors:
        sys.exit("\n".join(errors))
    print("Offline scan passed (empty runtime lock, reviewed imports, credential patterns).")


if __name__ == "__main__":
    scan()
