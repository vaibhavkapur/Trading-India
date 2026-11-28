"""Scan distributable source, configuration, fixtures, and portable JSON evidence."""

import json
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
excluded = {".venv", ".git", ".wheelhouse", ".ruff_cache", "__pycache__"}
files = []
for directory, subdirs, names in root.walk():
    subdirs[:] = [d for d in subdirs if d not in excluded]
    for name in names:
        relative = (directory / name).relative_to(root)
        if relative != Path("reports/payoff.html"):
            files.append(str(relative))
tool = Path(sys.executable).parent / "detect-secrets"
result = subprocess.run(  # noqa: S603 — local pinned scanner and enumerated paths
    [str(tool), "scan", "--all-files", *sorted(files)], cwd=root, capture_output=True, check=True
)
findings = json.loads(result.stdout)["results"]
if findings:
    raise SystemExit(f"Potential secrets in {sorted(findings)}")
print(f"Secret scan passed on {len(files)} files.")
