#!/usr/bin/env python3
"""Check that the running environment is exactly the lock file: ``make deps-check``.

Offline. Compares installed distributions with the ``name==version`` lines of the lock
file and reports anything missing, extra or at another version. Exit status 0 or 3.
"""

from __future__ import annotations

import json
import re
import sys
from importlib import metadata
from pathlib import Path

# Installers and this project itself are not dependencies.
IGNORED = {"pip", "setuptools", "wheel", "pkg-resources", "india-equity-backtesting-platform"}


def normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(path: Path) -> dict[str, str]:
    pins = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9._-]+)==([A-Za-z0-9.!+_-]+)", line)
        if not match:
            raise SystemExit(f"{path}:{number}: not an exact pin: {raw!r}")
        pins[normalise(match.group(1))] = match.group(2)
    return pins


def installed() -> dict[str, str]:
    found = {}
    for distribution in metadata.distributions():
        name = distribution.metadata["Name"]
        if name and normalise(name) not in IGNORED:
            found[normalise(name)] = distribution.version
    return found


def main(argv: list[str]) -> int:
    lock = read_lock(Path(argv[1] if len(argv) > 1 else "requirements.lock"))
    have = installed()
    problems = {
        "missing": sorted(set(lock) - set(have)),
        "not_in_lock": sorted(set(have) - set(lock)),
        "wrong_version": sorted(
            f"{name}: lock {lock[name]}, installed {have[name]}"
            for name in set(lock) & set(have)
            if lock[name] != have[name]
        ),
    }
    ok = not any(problems.values())
    sys.stdout.write(json.dumps({"pinned": len(lock), "matches_lock": ok, **problems}) + "\n")
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
