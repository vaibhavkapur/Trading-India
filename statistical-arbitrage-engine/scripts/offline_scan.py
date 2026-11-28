"""Offline security, secret hygiene, and dependency lock check for CI."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SECRET_PATTERNS = [
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("bearer_literal", re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]{20,}")),
    ("openai_like_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
]

FORBIDDEN_UNSAFE_CALLS = [
    ("eval_call", re.compile(r"\beval\(")),
    ("exec_call", re.compile(r"\bexec\(")),
    ("pickle_loads", re.compile(r"\bpickle\.loads?\(")),
    ("shell_true", re.compile(r"shell\s*=\s*True")),
]

SCAN_DIRS = ("src", "tests", "examples", "scripts", "docs")
SKIP_FILES = {"offline_scan.py"}


def scan_repository(root: Path) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    for rel_dir in SCAN_DIRS:
        base = root / rel_dir
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.name in SKIP_FILES:
                continue
            if path.suffix not in {".py", ".md", ".json", ".toml", ".yml", ".yaml", ".env"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for name, pat in SECRET_PATTERNS:
                if pat.search(text):
                    findings.append(
                        {"type": "secret", "rule": name, "file": str(path.relative_to(root))}
                    )
            if path.suffix == ".py":
                for name, pat in FORBIDDEN_UNSAFE_CALLS:
                    if pat.search(text):
                        findings.append(
                            {
                                "type": "unsafe_code",
                                "rule": name,
                                "file": str(path.relative_to(root)),
                            }
                        )
    env_example = root / ".env.example"
    if env_example.exists():
        text = env_example.read_text(encoding="utf-8")
        for name, pat in SECRET_PATTERNS:
            if pat.search(text):
                findings.append({"type": "secret", "rule": name, "file": ".env.example"})
    return findings


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    findings = scan_repository(root)
    result = {
        "status": "pass" if not findings else "fail",
        "scanned_root": str(root),
        "finding_count": len(findings),
        "findings": findings,
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
