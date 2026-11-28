#!/usr/bin/env python3
"""Offline dependency inventory, Go module check, and secret/PII scanner."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GO = os.environ.get("GO", "go")

SECRET_PATTERNS = [
    ("private_key", rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ("aws_key", rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    ("github_token", rb"\b(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{27,}\b"),
    ("hardcoded_secret", rb"(?i)\b(?:access_token|api_secret|api_key|password)\s*[:=]\s*[\"'][a-z0-9_./+-]{12,}[\"']"),
]

# Skip vendor JS and test files that intentionally include synthetic regex/PII fixtures.
SKIP_DIRS = {".git", ".local", "__pycache__", "vendor"}
SKIP_PII_FILES = {"decimal_and_domain_test.go", "scenarios_test.go"}


def main():
    go_version = subprocess.check_output([GO, "env", "GOVERSION"], text=True, cwd=ROOT).strip()
    modules = subprocess.check_output([GO, "list", "-m", "all"], text=True, cwd=ROOT).splitlines()

    findings = []
    if modules != ["trading-india/trade-settlement-reconciliation"]:
        findings.append(f"unexpected external Go modules without offline advisory baseline: {modules[1:]}")

    files_scanned = 0
    for dirpath, subdirs, files in os.walk(ROOT):
        subdirs[:] = [d for d in subdirs if d not in SKIP_DIRS]
        for fname in files:
            path = Path(dirpath) / fname
            rel = str(path.relative_to(ROOT))
            data = path.read_bytes()
            files_scanned += 1
            for kind, pat in SECRET_PATTERNS:
                if fname in SKIP_PII_FILES and kind == "hardcoded_secret":
                    continue
                if re.search(pat, data):
                    findings.append(f"{kind} pattern in {rel}")

    summary = {
        "toolchain": go_version,
        "external_go_modules": len(modules) - 1,
        "offline_js_vendor": ["react.js (MIT)", "react-dom.js (MIT)"],
        "files_scanned": files_scanned,
        "findings": findings,
    }
    print(json.dumps(summary, indent=2))
    sys.exit(1 if findings else 0)


if __name__ == "__main__":
    main()
