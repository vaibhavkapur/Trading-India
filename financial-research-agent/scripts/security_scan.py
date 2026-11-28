"""Offline security checks: secrets, real-data markers and dependency pinning.

    python scripts/security_scan.py            # scan the project, exit 1 on any finding
    python scripts/security_scan.py --self-test

Uses the standard library only and never opens a network connection. It complements, and does not
replace, a vulnerability audit against an advisory database (`make audit`, which needs network).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", ".state", ".scratch", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", "build"}
TEXT_SUFFIXES = {
    ".py", ".md", ".json", ".toml", ".txt", ".lock", ".html", ".yml", ".yaml", ".cfg", ".ini", ".example", "",
}  # fmt: skip
MAX_BYTES = 2_000_000

SECRET_PATTERNS = {
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "AWS access key id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    "JSON web token": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    "bearer credential": re.compile(r"\b[Bb]earer\s+[A-Za-z0-9._~+/-]{24,}=*"),
    "credential in URL": re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]{3,}@"),
    "assigned secret": re.compile(
        r"""(?ix)\b(?:api[_-]?key|api[_-]?secret|access[_-]?token|refresh[_-]?token|client[_-]?secret|
        enctoken|request[_-]?token|totp[_-]?secret|password|passwd)\b\s*[:=]\s*["']?[A-Za-z0-9+/_\-]{12,}"""
    ),
}
# Real Indian ISINs start with INE (equity) or INF (funds); fixtures must use the reserved ZZ prefix.
REAL_ISIN = re.compile(r"\bIN[EF][0-9A-Z]{8}[0-9]\b")
# Synthetic documents may only be attributed to reserved example domains.
REAL_HOST = re.compile(r"https?://(?:[a-z0-9-]+\.)*(?:nseindia|bseindia|sebi|mca)\.(?:com|gov\.in)", re.I)
REAL_HOST_ALLOWED = (
    "config/source_registry.v1.json",
    "docs/",
    "README.md",
    "plan.md",
    "tests/",
    "scripts/security_scan.py",
)


def files() -> list[Path]:
    found = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.suffix.lower() in TEXT_SUFFIXES and path.stat().st_size <= MAX_BYTES:
            found.append(path)
    return found


def scan_text(name: str, text: str) -> list[str]:
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        if "security-scan: ignore" in line:
            continue
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(line):
                findings.append(f"{name}:{number}: possible {label}")
        if name.startswith(("fixtures/", "examples/", "reports/")) and REAL_ISIN.search(line):
            findings.append(f"{name}:{number}: ISIN with a real Indian prefix in synthetic data")
        if REAL_HOST.search(line) and not name.startswith(REAL_HOST_ALLOWED):
            findings.append(
                f"{name}:{number}: real exchange or regulator URL outside the registry and documentation"
            )
    return findings


def scan_layout() -> list[str]:
    findings = []
    for path in ROOT.rglob(".env*"):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.name != ".env.example":
            findings.append(f"{path.relative_to(ROOT)}: environment file must not be committed")
    example = ROOT / ".env.example"
    if example.is_file():
        for number, line in enumerate(example.read_text(encoding="utf-8").splitlines(), start=1):
            key, _, value = line.partition("=")
            if (
                not line.startswith("#")
                and re.search(r"token|secret|password|key", key, re.I)
                and value.strip()
            ):
                findings.append(f".env.example:{number}: secret-like variable has a value")
    return findings


def scan_lock() -> list[str]:
    """Every requirement is pinned to one exact version, and the active environment matches it."""
    findings = []
    lock = ROOT / "requirements.lock"
    if not lock.is_file():
        return ["requirements.lock is missing"]
    pinned: dict[str, str] = {}
    for number, raw in enumerate(lock.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        requirement = line.split(";", 1)[0].strip()
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.!+-]+)", requirement)
        if not match:
            findings.append(f"requirements.lock:{number}: not pinned to an exact version: {line}")
            continue
        pinned[re.sub(r"[-_.]+", "-", match.group(1)).lower()] = match.group(2)
    try:
        from importlib import metadata
    except ImportError:  # pragma: no cover
        return findings
    for name, version in sorted(pinned.items()):
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue  # optional on this interpreter (environment markers) or checked by `make setup`
        if installed != version:
            findings.append(f"installed {name} {installed} differs from the locked {version}")
    return findings


def self_test() -> int:
    samples = {
        "private key block": "-----BEGIN RSA " + "PRIVATE KEY-----",
        "AWS access key id": "AKIA" + "ABCDEFGHIJKLMNOP",
        "assigned secret": "api_key = '" + "a1b2c3d4e5f6g7h8" + "'",
        "credential in URL": "https://user:" + "hunter2pass" + "@example.test/x",
        "bearer credential": "Authorization: Bearer " + "abcdefghijklmnopqrstuvwxyz012345",
    }
    missed = [
        label for label, text in samples.items() if not any(label in f for f in scan_text("sample.txt", text))
    ]
    clean = scan_text("sample.txt", "api_key: str | None = None  # read from the environment\nFRA_PORT=8710")
    isin = scan_text("fixtures/x.json", '"isin": "INE' + '002A01018"')
    if missed or clean or not isin:
        print(
            f"self-test failed: missed={missed} false_positives={clean} isin_detected={bool(isin)}",
            file=sys.stderr,
        )
        return 1
    print("security scan self-test passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    findings = scan_layout() + scan_lock()
    scanned = files()
    for path in scanned:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        findings += scan_text(str(path.relative_to(ROOT)), text)
    if findings:
        print("\n".join(findings), file=sys.stderr)
        print(f"security scan: {len(findings)} finding(s) in {len(scanned)} files", file=sys.stderr)
        return 1
    print(f"security scan: no findings in {len(scanned)} files (secrets, real-data markers, dependency pins)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
