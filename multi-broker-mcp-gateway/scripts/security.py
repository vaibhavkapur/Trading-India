"""Offline dependency advisory check and project-wide secret scan."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "uv.lock"
ADVISORIES = ROOT / "docs" / "pypi-advisories.json"


def packages():
    return sorted(
        (p["name"], p["version"])
        for p in tomllib.loads(LOCK.read_text())["package"]
        if "registry" in p["source"]
    )


def lookup(pair):
    name, version = pair
    if not all(re.fullmatch(r"[a-zA-Z0-9.-]+", part) for part in pair):
        raise ValueError("unexpected package coordinate")
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    with urlopen(url, timeout=20) as response:  # noqa: S310 - fixed HTTPS PyPI origin
        metadata = json.load(response)
    if metadata["info"]["version"] != version:
        raise ValueError("unexpected version")
    return {
        "name": name,
        "version": version,
        "active_advisories": sorted(
            v["id"] for v in metadata["vulnerabilities"] if not v.get("withdrawn")
        ),
    }


def refresh():
    with ThreadPoolExecutor(max_workers=6) as pool:
        records = list(pool.map(lookup, packages()))
    ADVISORIES.write_text(
        json.dumps(
            {
                "source": "https://pypi.org/pypi/{project}/{version}/json",
                "checked_at": datetime.now(UTC).isoformat(),
                "lock_sha256": hashlib.sha256(LOCK.read_bytes()).hexdigest(),
                "releases": records,
            },
            indent=2,
        )
        + "\n"
    )


def verify():
    snapshot = json.loads(ADVISORIES.read_text())
    releases = snapshot["releases"]
    if (
        snapshot["lock_sha256"] != hashlib.sha256(LOCK.read_bytes()).hexdigest()
        or [(r["name"], r["version"]) for r in releases] != packages()
    ):
        raise SystemExit("Dependency lock changed. Refresh the advisory snapshot.")
    findings = [r["name"] for r in releases if r["active_advisories"]]
    if findings:
        raise SystemExit(f"Advisories found for {', '.join(findings)}")
    ignored = {".git", ".venv", ".cache", ".ruff_cache", "__pycache__", "build"}
    files = []
    for directory, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in ignored)
        for name in sorted(names):
            path = Path(directory, name)
            if not path.is_symlink():
                files.append(str(path.relative_to(ROOT)))
    scanner = str(Path(sys.executable).parent / "detect-secrets")
    scan = subprocess.run(  # noqa: S603 - fixed local scanner, no shell
        [
            scanner,
            "scan",
            "--no-verify",
            "--all-files",
            "--exclude-lines",
            r'^\s*"(lock|fixture)_sha256": "[a-f0-9]{64}",?\s*$',
            *files,
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    flagged = list(json.loads(scan.stdout)["results"])
    if flagged:
        raise SystemExit(f"Potential secrets in {', '.join(flagged)}")
    print(
        f"Scanned {len(files)} files and {len(releases)} locked releases. Advisory snapshot {snapshot['checked_at']}."
    )


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--refresh", action="store_true")
    if args.parse_args().refresh:
        refresh()
    else:
        verify()
