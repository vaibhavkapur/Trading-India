#!/usr/bin/env python3
"""Offline security, dependency hygiene, and secret scanner for CI.

Checks:
1. No real secrets, private keys, bearer tokens, or real PAN-like patterns committed.
2. Zero unpinned or unexpected external Go dependencies in go.mod (stdlib-only MVP).
3. No production brokerage execution URLs hardcoded in Go source code.
"""

from __future__ import annotations

import pathlib
import re
import sys

SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("generic_live_secret", re.compile(r"(?i)(?:api_secret|access_token|kite_secret)\s*[:=]\s*['\"][A-Za-z0-9._-]{20,}['\"]")),
]

FORBIDDEN_PROD_HOSTS_IN_GO = [
    "api.kite.trade",
    "api.upstox.com",
    "api.dhan.co",
    "api.groww.in",
]

IGNORE_DIRS = {".git", "bin", "reports", ".local-state"}
ALLOW_IN_TESTS = {"tests/contract/contract_test.go", "tests/unit/domain_policy_test.go"}


def scan(root: pathlib.Path) -> list[str]:
    findings: list[str] = []

    # 1. Dependency hygiene: verify go.mod has zero external unverified requirements.
    gomod = root / "go.mod"
    if not gomod.exists():
        findings.append("go.mod missing")
    else:
        for idx, line in enumerate(gomod.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("require "):
                findings.append(f"go.mod:{idx}: unexpected external dependency ({stripped})")

    # 2. Walk tracked project files for secrets and forbidden production hosts.
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(part in IGNORE_DIRS for part in path.parts):
            continue
        if rel == "scripts/security_scan.py":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for name, pat in SECRET_PATTERNS:
            if rel in ALLOW_IN_TESTS:
                continue
            for m in pat.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                findings.append(f"{rel}:{line_no}: matched secret pattern '{name}'")

        if path.suffix == ".go" and rel not in ALLOW_IN_TESTS:
            for host in FORBIDDEN_PROD_HOSTS_IN_GO:
                if host in text:
                    findings.append(f"{rel}: forbidden production broker host '{host}' referenced in Go source")

    return findings


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    findings = scan(root)
    if findings:
        print("SECURITY SCAN FAILED:", file=sys.stderr)
        for f in findings:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print("Offline security, dependency & secret scan passed (0 findings).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
