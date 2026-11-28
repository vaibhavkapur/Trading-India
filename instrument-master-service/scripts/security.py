"""Offline module inventory, Go release-line advisory check and credential scan."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
go = os.environ.get("GO", "go")
baseline = json.loads((root/"security/go-1.27.json").read_text())
version = subprocess.check_output([go, "env", "GOVERSION"], text=True).strip()
numeric = re.fullmatch(r"go(\d+)\.(\d+)\.(\d+)", version)
if not numeric or ".".join(numeric.groups()[:2]) != baseline["release_line"]:
    sys.exit("Update the pinned advisory baseline for this Go release line")
patch = int(numeric.group(3))
findings = sorted({v["id"] for variants in baseline["modules"].values() for v in variants
                   if patch < int(re.match(r"1\.27\.(\d+)", v["fixed"]).group(1))})
modules = subprocess.check_output([go, "list", "-m", "all"], text=True).splitlines()
if modules != ["trading-india/instrument-master-service"]:
    sys.exit("An external Go module needs an offline advisory baseline")
patterns = [
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    rb"\b(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{27,}\b",
    rb"(?i)\b(?:access_token|api_secret|api_key|password)\s*[:=]\s*[\"'][a-z0-9_./+-]{12,}[\"']",
]
checked = 0
for directory, subdirs, files in os.walk(root):
    subdirs[:] = [d for d in subdirs if d not in {".git", ".local", "__pycache__"}]
    for name in files:
        path = Path(directory)/name
        data = path.read_bytes()
        checked += 1
        if any(re.search(regex, data) for regex in patterns):
            findings.append("credential pattern in " + str(path.relative_to(root)))
print(json.dumps(dict(toolchain=version, external_modules=len(modules)-1,
                      advisory_snapshot=baseline["retrieved"], files_scanned=checked, findings=findings)))
sys.exit(bool(findings))
