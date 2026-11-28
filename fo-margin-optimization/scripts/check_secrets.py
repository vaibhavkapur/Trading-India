"""Offline scan of project sources, including untracked files, without echoing matches."""

import json
import subprocess  # noqa: S404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
paths = sorted(
    p.name
    for p in ROOT.iterdir()
    if p.name not in {".git", ".venv", ".wheelhouse", ".ruff_cache", "__pycache__", "reports"}
)
scan = subprocess.run(  # noqa: S603
    [
        str(Path(sys.executable).parent / "detect-secrets"),
        "scan",
        "--all-files",
        "--no-verify",
        "--exclude-files",
        r"(__pycache__/|\.pyc$)",
        *paths,
    ],
    cwd=ROOT,
    capture_output=True,
    check=True,
)
results = json.loads(scan.stdout)["results"]
if results:
    raise SystemExit("Review potential secrets in " + ", ".join(sorted(results)))
print("Offline secret scan passed.")
