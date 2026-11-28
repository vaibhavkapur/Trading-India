"""Offline secret and PII scanner for repository hygiene."""

from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("live_api_token_assignment", re.compile(r"(ZERODHA|GROWW|UPSTOX|DHAN)_API_TOKEN\s*=\s*\S+")),
    ("indian_pan_literal", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")),
)

SKIP_DIRS = {".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", "reports"}
SKIP_FILES = {"check_secrets.py", "observability.py", "evaluate.py"}


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    findings: list[str] = []

    for path in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file() or path.name in SKIP_FILES:
            continue
        if path.suffix in {".pyc", ".png", ".jpg", ".whl"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            for name, pattern in PATTERNS:
                if pattern.search(line):
                    rel = path.relative_to(root)
                    findings.append(f"{rel}:{lineno}: matched '{name}'")

    if findings:
        for item in findings:
            print(f"SECRET SCAN FAIL: {item}", file=sys.stderr)
        return 1
    print("OK: Secret & PII scan passed with 0 findings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
