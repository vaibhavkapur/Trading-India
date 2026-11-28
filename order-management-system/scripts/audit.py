"""Verify the vendored runtime against a pinned OSV batch and scan tracked inputs offline."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "security" / "dependencies.json"


def digest_tree(directory):
    digest = hashlib.sha256()
    for file in sorted(path for path in directory.rglob("*") if path.is_file()):
        digest.update(file.relative_to(directory).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def audit():
    snapshot = json.loads(SNAPSHOT.read_text())
    errors = []
    manifest = (ROOT / "vendor/modules.txt").read_text().splitlines()
    go_mod = (ROOT / "go.mod").read_text()
    modules = dict(re.findall(r"^\s*(github\.com/[^\s]+) v([^\s]+)$", go_mod, re.M))
    vendor_modules = dict(re.findall(r"^# ([^ ]+) v([^\s]+)$", "\n".join(manifest), re.M))
    scanned = {}
    for package in snapshot["packages"]:
        name, version = package["name"], package["version"]
        if package["ecosystem"] == "Go":
            scanned[name] = version
        if package["osv_result"].get("vulns"):
            errors.append(f"OSV advisory for {name}@{version}")
    if scanned != modules or scanned != vendor_modules:
        errors.append("Go dependency coverage differs from OSV snapshot")
    for directory, expected in snapshot["sha256_trees"].items():
        if digest_tree(ROOT / directory) != expected:
            errors.append(f"dependency contents changed in {directory}")
    signatures = [
        rb"-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----",
        rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
        rb"\b(?:ghp_|github_pat_|sk-live-)[A-Za-z0-9_]{20,}",
        rb"(?i)\b(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\x22][a-z0-9/+=._-]{16,}['\x22]",
    ]
    # Walk only source inputs. Local runtime DBs and build products are ignored.
    paths = [p for p in ROOT.iterdir() if p.is_file() and p.name != ".env"]
    for name in ("cmd", "docs", "examples", "fixtures", "internal", "scripts",
                 "security", "web", "vendor", ".github"):
        paths.extend(p for p in (ROOT / name).rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    for file in paths:
        data = file.read_bytes()
        if any(re.search(pattern, data) for pattern in signatures):
            errors.append(f"possible credential in {file.relative_to(ROOT)}")
    if errors:
        sys.exit("\n".join(errors))
    print(f"Checked {len(snapshot['packages'])} runtime packages against OSV snapshot "
          f"{snapshot['checked_on']}; verified dependency contents and scanned {len(paths)} files.")


if __name__ == "__main__":
    audit()
