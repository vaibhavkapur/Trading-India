"""Freeze release-specific PyPI advisory lookups for replay in disconnected CI."""

import argparse
import http.client
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "docs/dependency-advisories.json"


def release(pin):
    name, ver = pin.split("==")
    conn = http.client.HTTPSConnection("pypi.org", timeout=10)
    try:
        conn.request("GET", f"/pypi/{name}/{ver}/json")
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError(f"PyPI lookup failed for {pin} ({res.status})")
        data = json.loads(res.read())
    finally:
        conn.close()
    if data["info"]["version"] != ver:
        raise ValueError("release mismatch")
    return pin, [x["id"] for x in data["vulnerabilities"] if not x.get("withdrawn")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true")
    refresh = parser.parse_args().refresh
    pins = (ROOT / "requirements.lock").read_text().splitlines()
    if not pins or not all(re.fullmatch(r"[\w.-]+==[\w.]+", line) for line in pins):
        raise SystemExit("expected exact release pins")
    if refresh:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = dict(pool.map(release, pins))
        REGISTER.write_text(
            json.dumps(
                {
                    "source": "PyPI release JSON vulnerabilities",
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "releases": results,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
    data = json.loads(REGISTER.read_text())
    releases = data["releases"]
    if set(releases) != set(pins):
        raise SystemExit("dependency pins differ from advisory snapshot")
    for pin in pins:
        name, ver = pin.split("==")
        if version(name) != ver or releases[pin]:
            raise SystemExit(f"dependency check failed for {pin}: {releases[pin]}")
    print(f"{len(pins)} installed releases match the advisory snapshot from {data['checked_at']}")


if __name__ == "__main__":
    main()
