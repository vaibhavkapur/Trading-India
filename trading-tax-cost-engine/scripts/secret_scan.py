"""Offline secret, credential, PAN, and non-synthetic ISIN scanner (zero external deps)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".venv",
    ".local",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "build",
    "dist",
}
SKIP_SUFFIXES = {".pyc", ".sqlite3"}

_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_ISIN_RE = re.compile(r"\bIN[EF][0-9A-Z]{9}\b")
_SYNTHETIC_ISIN_RE = re.compile(r"\bINE0SYN[A-Z]{2}[0-9]{3}\b")
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Private key header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    (
        "Hardcoded secret assignment",
        re.compile(
            r"""(?i)\b(?:api_secret|access_token|bearer_token|client_secret|password)\s*=\s*["'][^"'\s]{8,}["']"""
        ),
    ),
]
_SYNTHETIC_ONLY_DIRS = {"fixtures", "examples", "reports"}


def iter_project_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or path.suffix in SKIP_SUFFIXES:
            continue
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        files.append(path)
    return files


def scan(root: Path) -> dict[str, Any]:
    files = iter_project_files(root)
    findings: list[dict[str, Any]] = []

    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            findings.append({"file": rel, "line": 0, "type": "Non-UTF8 binary file"})
            continue

        synthetic_only = rel.split("/", 1)[0] in _SYNTHETIC_ONLY_DIRS
        for lineno, line in enumerate(lines, start=1):
            if _PAN_RE.search(line):
                findings.append({"file": rel, "line": lineno, "type": "PAN-shaped identifier"})
            if synthetic_only:
                for isin in _ISIN_RE.findall(line):
                    if not _SYNTHETIC_ISIN_RE.fullmatch(isin):
                        findings.append({"file": rel, "line": lineno, "type": "Non-synthetic ISIN"})
            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append({"file": rel, "line": lineno, "type": label})

    return {
        "tool": "offline_secret_and_pii_scan",
        "files_scanned": len(files),
        "findings": findings,
        "clean": len(findings) == 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Output JSON result")
    args = parser.parse_args()
    result = scan(PROJECT_ROOT)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for f in result["findings"]:
            print(f"{f['file']}:{f['line']}: {f['type']}")
        print(
            f"secret_scan: {result['files_scanned']} files scanned, {len(result['findings'])} finding(s)"
        )
    return 0 if result["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
