#!/usr/bin/env python3
"""Offline secret scan for this repository. Standard library only.

    python scripts/secret_scan.py [--json reports/secret-scan.json] [ROOT]

What it looks for
    1. Credentials in a recognisable provider format (private key blocks,
       cloud and source-host keys, JWTs, credentials inside URLs).
    2. Anything assigned to a name that says it is a credential (token,
       secret, password, api key, ...) whose value is not visibly synthetic.
       This project only ever needs placeholder credentials, so every such
       literal must contain a word such as ``fixture``, ``dev`` or ``test``.
    3. Long random-looking strings.
    4. Files that should never be committed (.env, key files).
    5. Values that look like an Indian PAN, since no account data belongs here.

A line can be exempted with the comment ``pragma: allowlist secret``. Lock
files are skipped because they consist of integrity hashes.

Limits: this is pattern matching. It finds common accidents; it does not
prove that a tree is free of secrets, and it does not look at git history.

Exit status: 0 clean, 1 findings, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

SKIP_DIRS = {
    ".git", ".venv", "venv", ".tooling", "node_modules", "bin", "data", "dist",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", "__pycache__", ".idea", ".vscode",
}  # fmt: skip
SKIP_FILES = {"uv.lock", "package-lock.json", "go.sum"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".woff", ".woff2"}
FORBIDDEN_NAMES = re.compile(
    r"^(\.env(\..+)?|.*\.pem|.*\.p12|.*\.pfx|.*\.keystore|.*\.jks|id_(rsa|dsa|ecdsa|ed25519)|"
    r"credentials(\.json)?|\.netrc|\.npmrc|\.pypirc)$"
)
ALLOWED_NAMES = {".env.example"}
PRAGMA = "pragma: allowlist secret"
MAX_BYTES = 5 * 1024 * 1024

# A credential-like literal is acceptable only if it says what it is.
SYNTHETIC_WORDS = re.compile(
    r"fixture|dev|test|example|sample|synthetic|placeholder|dummy|fake|changeme|change-me|redacted|unit|not-a-|invalid",
    re.IGNORECASE,
)

PROVIDER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private-key-block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("llm-api-key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("json-web-token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("credentials-in-url", re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:[^/\s:@'\"]+@")),
    ("pan-like-identifier", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")),
]

CREDENTIAL_NAME = (
    r"(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|private[_-]?key|credential|authorization)"
)
ASSIGNMENT = re.compile(
    rf"""(?ix)
    \b[\w.-]*{CREDENTIAL_NAME}[\w.-]*      # a name that says it holds a credential
    ["']?\s*(?::=|[:=])\s*                 # assigned or mapped
    (?P<quote>["'`])(?P<value>[^"'`\s]{{12,}})(?P=quote)
    """
)
ENV_LINE = re.compile(
    rf"(?i)^\s*(?:export\s+)?(?P<name>[A-Z0-9_]*{CREDENTIAL_NAME}[A-Z0-9_]*)\s*=\s*(?P<value>\S.*)$"
)
BEARER = re.compile(r"\bBearer\s+(?P<value>[A-Za-z0-9._~+/-]{16,}=*)")
RANDOM_LOOKING = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{32,}(?![A-Za-z0-9+/_=-])")
HEX = re.compile(r"^[0-9a-fA-F]+$")
URL_QUERY_CREDENTIAL = re.compile(rf"(?i)[?&][\w.-]*{CREDENTIAL_NAME}[\w.-]*=(?P<value>[^&\s\"'#]{{8,}})")
# A value that is labelled as a digest, either by its own prefix ("sha256:...")
# or by the name it is assigned to ("head_hash": "..."), is not a credential.
DIGEST_CONTEXT = re.compile(
    r"""(?ix)(?:
        sha(?:1|256|384|512)[:-] | h1:
      | [\w.-]*(?:hash|digest|checksum|sha256|commit|revision|integrity)[\w.-]*["'`]?\s*(?::=|[:=])\s*["'`]?
    )$"""
)
IN_URL = re.compile(r"https?://[^\s\"'<>?#]*$")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    excerpt: str


def entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def redact(value: str) -> str:
    """Enough of a value to find it, never enough to use it."""
    return f"{value[:4]}…({len(value)} chars)" if len(value) > 8 else "…"


def looks_random(value: str, before: str) -> bool:
    if DIGEST_CONTEXT.search(before):
        return False
    if IN_URL.search(before):
        return False  # a path segment of a link (query strings are checked separately)
    if HEX.match(value):
        return len(value) >= 40 and entropy(value) >= 3.0
    # Mixed-case text with digits scattered through it. Identifiers also mix
    # case and digits, but keep their digits together (``Sha256``, ``2026``).
    classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
    digit_runs = len(re.findall(r"[0-9]+", value))
    return classes == 3 and digit_runs >= 3 and entropy(value) >= 4.2


def scan_text(path: str, text: str, *, env_file: bool = False) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if PRAGMA in line:
            continue
        seen: set[tuple[int, int]] = set()

        def add(
            rule: str,
            start: int,
            end: int,
            value: str,
            number: int = number,
            seen: set[tuple[int, int]] = seen,
        ) -> None:
            if any(start < e and s < end for s, e in seen):
                return  # one finding per span is enough
            seen.add((start, end))
            findings.append(Finding(path, number, rule, redact(value)))

        for rule, pattern in PROVIDER_PATTERNS:
            for match in pattern.finditer(line):
                add(rule, match.start(), match.end(), match.group(0))
        for match in ASSIGNMENT.finditer(line):
            value = match.group("value")
            if not SYNTHETIC_WORDS.search(value) and not value.startswith(("$", "<", "{")):
                add(
                    "credential-literal-not-marked-synthetic", match.start("value"), match.end("value"), value
                )
        for match in BEARER.finditer(line):
            value = match.group("value")
            if not SYNTHETIC_WORDS.search(value):
                add("bearer-literal-not-marked-synthetic", match.start("value"), match.end("value"), value)
        for match in URL_QUERY_CREDENTIAL.finditer(line):
            value = match.group("value")
            if not SYNTHETIC_WORDS.search(value) and not value.startswith(("$", "<", "{")):
                add("credential-in-url-query", match.start("value"), match.end("value"), value)
        if env_file:
            match = ENV_LINE.match(line)
            if match:
                value = match.group("value").strip().strip("\"'")
                if value and not SYNTHETIC_WORDS.search(value):
                    add("credential-in-env-file", match.start("value"), match.end("value"), value)
        for match in RANDOM_LOOKING.finditer(line):
            if looks_random(match.group(0), line[: match.start()]):
                add("random-looking-string", match.start(), match.end(), match.group(0))
    return findings


def iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        files.extend(Path(directory) / name for name in sorted(filenames))
    return files


def scan_tree(root: Path) -> tuple[list[Finding], int]:
    findings: list[Finding] = []
    scanned = 0
    for path in iter_files(root):
        relative = path.relative_to(root).as_posix()
        name = path.name
        if FORBIDDEN_NAMES.match(name) and name not in ALLOWED_NAMES:
            findings.append(Finding(relative, 0, "file-should-not-be-committed", name))
            continue
        if name in SKIP_FILES or path.suffix.lower() in BINARY_SUFFIXES or path.is_symlink():
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            findings.append(Finding(relative, 0, "unreadable-file", type(exc).__name__))
            continue
        if len(raw) > MAX_BYTES:
            findings.append(Finding(relative, 0, "file-too-large-to-scan", f"{len(raw)} bytes"))
            continue
        if b"\x00" in raw[:8192]:
            continue  # binary
        scanned += 1
        env_file = name.startswith(".env") or name.endswith(".env")
        findings.extend(scan_text(relative, raw.decode("utf-8", errors="replace"), env_file=env_file))
    return findings, scanned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("root", nargs="?", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", type=Path, help="write findings here as JSON")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(f"{args.root} is not a directory", file=sys.stderr)
        return 2

    findings, scanned = scan_tree(args.root)
    for f in findings:
        print(f"{f.path}:{f.line}: {f.rule}: {f.excerpt}")
    print(f"secret scan: {scanned} files scanned, {len(findings)} finding(s)")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "schema_version": "1.0",
            "tool": "scripts/secret_scan.py",
            "files_scanned": scanned,
            "findings": [asdict(f) for f in findings],
            "limits": "pattern matching over the working tree; not a proof of absence; git history not scanned",
        }
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
