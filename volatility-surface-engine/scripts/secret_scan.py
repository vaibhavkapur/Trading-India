"""Offline secret scanner for CI verification (never requires network access)."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Tuple

PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("live_bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{24,}")),
    (
        "non_empty_env_secret",
        re.compile(r"^(?:VSE_PROVIDER_API_KEY|VSE_PROVIDER_ACCESS_TOKEN)=\S+", re.MULTILINE),
    ),
]

SKIP_DIRS = {
    ".venv",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "reports",
}
TEXT_SUFFIXES = {".py", ".md", ".toml", ".json", ".yml", ".yaml", ".txt", ".example", ""}


def scan_directory(root: Path) -> List[str]:
    findings: List[str] = []
    for path in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.name == "secret_scan.py":
            continue
        if path.suffix not in TEXT_SUFFIXES and path.name != "Makefile":
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pattern in PATTERNS:
            if pattern.search(content):
                findings.append(f"{path}: matched {label}")
    return findings


def main() -> int:
    findings = scan_directory(Path("."))
    if findings:
        print("Secret scan FAILED:", file=sys.stderr)
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("Secret scan passed (0 findings).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
