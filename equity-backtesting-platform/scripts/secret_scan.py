#!/usr/bin/env python3
"""Offline secret scan: ``make secret-scan``.

Looks through the project's text files for things that should never be committed:
private keys, well-known credential formats, credential-looking assignments, and any
``.env`` file other than ``.env.example``. It is a pattern scan, so it can miss a secret
and it can flag a harmless line; a harmless line can be marked with ``secret-scan: allow``
on the same line, which shows up in review.

Exit status: 0 clean, 3 findings.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".pytest_tmp",
    ".ruff_cache",
    "data",
    "runs",
    "reports",
    "node_modules",
    "build",
    "dist",
}  # generated or third-party; directories named .venv* are skipped too
SKIP_SUFFIXES = {".parquet", ".duckdb", ".pyc", ".png", ".jpg", ".gif", ".pdf", ".zip", ".gz"}
ALLOW = "secret-scan: allow"
MAX_BYTES = 2_000_000

RULES = (
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----")),
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("json_web_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.")),
    ("url_with_password", re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]{3,}@")),
    (
        "credential_assignment",
        re.compile(
            r"""(?ix)
            \b[\w.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|access[_-]?key|totp|otp)[\w.-]*
            ["']?\s*[:=]\s*
            ["']([^"'\s]{12,})["']
            """
        ),
    ),
)
PLACEHOLDER = re.compile(r"(?i)^(?:x+|\*+|<.*>|\$\{.*\}|changeme|example|redacted|\[redacted\])$")


def files():
    for path in sorted(ROOT.rglob("*")):
        relative = path.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.startswith(".venv") for part in relative.parts):
            continue
        if path.is_file() and path.suffix not in SKIP_SUFFIXES:
            yield path, relative


def scan() -> list[dict]:
    findings = []
    for path, relative in files():
        name = relative.name
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            findings.append({"file": str(relative), "line": 0, "rule": "env_file_present"})
        if path.stat().st_size > MAX_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if ALLOW in line:
                continue
            for rule, pattern in RULES:
                match = pattern.search(line)
                if not match:
                    continue
                if rule == "credential_assignment" and PLACEHOLDER.match(match.group(1)):
                    continue
                # The matched text is deliberately not echoed.
                findings.append({"file": str(relative), "line": number, "rule": rule})
    return findings


def env_example_findings() -> list[dict]:
    """``.env.example`` may only name settings and give non-secret defaults."""
    path = ROOT / ".env.example"
    if not path.exists():
        return [{"file": ".env.example", "line": 0, "rule": "env_example_missing"}]
    allowed = {"TRADING_MODE", "EBP_LOG_LEVEL", "EBP_RUNS_DIR", "EBP_DEBUG"}
    findings = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key = line.split("=", 1)[0].strip()
        if key not in allowed:
            findings.append({"file": ".env.example", "line": number, "rule": "unexpected_setting"})
    return findings


def main() -> int:
    findings = scan() + env_example_findings()
    scanned = sum(1 for _ in files())
    sys.stdout.write(
        json.dumps(
            {"files_scanned": scanned, "findings": findings, "clean": not findings}, indent=2
        )
        + "\n"
    )
    return 0 if not findings else 3


if __name__ == "__main__":
    sys.exit(main())
