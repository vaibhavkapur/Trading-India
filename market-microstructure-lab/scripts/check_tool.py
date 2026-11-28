"""Keep lint and formatting reproducible using the preinstalled offline tool."""

import subprocess
import sys
from pathlib import Path

pin = Path("requirements-dev.txt").read_text().strip().replace("==", " ")
try:
    installed = subprocess.check_output([sys.argv[1], "--version"], text=True).strip()
except (OSError, subprocess.SubprocessError):
    sys.exit(f"Provision {pin} in PATH or set RUFF=/path/to/ruff (docs/runbook.md).")
if pin != installed:
    sys.exit(f"Expected {pin}, found {installed}.")
