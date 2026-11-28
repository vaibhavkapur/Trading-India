#!/usr/bin/env python3
"""Offline dependency policy, network-isolation check, secret scan, and private-capture guard."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE = {".git", ".local", ".cache", "out", "__pycache__"}

SECRET_PATTERNS = [
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}",
    rb"gh[pousr]_[A-Za-z0-9]{36,}",
    rb"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}",
    rb"""(?i)(?:access[_-]?token|api[_-]?key|api[_-]?secret|authorization|password)\s*["']?\s*[:=]\s*["'](?:Bearer )?[A-Za-z0-9._/+\-=]{12,}["']""",
]

PRIVATE_CAPTURE_SUFFIXES = (".private.jsonl", ".private.trec", ".private.parquet", ".parquet", ".pcap")


def walk_files(directory: Path):
    for path in sorted(directory.iterdir()):
        if path.name in EXCLUDE or path.is_symlink():
            continue
        if path.is_dir():
            yield from walk_files(path)
        elif path.is_file():
            yield path


def check_committed_fixtures(failures: list[str]) -> int:
    fixtures_dir = ROOT / "fixtures"
    if not fixtures_dir.exists():
        failures.append("missing fixtures/ directory")
        return 0
    manifests_checked = 0
    for path in walk_files(fixtures_dir):
        rel = str(path.relative_to(ROOT))
        if path.name.endswith(PRIVATE_CAPTURE_SUFFIXES) or "private" in path.parts:
            failures.append(f"private capture artifact committed: {rel}")
            continue
        if path.name.startswith("manifest") and path.suffix == ".json":
            manifests_checked += 1
            data = json.loads(path.read_text(encoding="utf-8"))
            prov = data.get("provenance", {})
            if prov.get("data_rights") != "synthetic" or prov.get("synthetic") is not True:
                failures.append(f"non-synthetic manifest committed: {rel}")
            if data.get("execution_mode") != "fixture":
                failures.append(f"non-fixture manifest mode committed: {rel}")
        elif path.suffix == ".jsonl":
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                rec = json.loads(line)
                prov = rec.get("provenance", {})
                if prov.get("data_rights") != "synthetic" or prov.get("synthetic") is not True:
                    failures.append(f"non-synthetic event committed in {rel}:{lineno}")
                    break
    if manifests_checked == 0:
        failures.append("no synthetic manifest found in fixtures/")
    return manifests_checked


def main(go_bin: str) -> int:
    failures: list[str] = []

    modules = subprocess.check_output([go_bin, "list", "-m", "all"], cwd=ROOT, text=True).splitlines()
    if modules != ["trading-india/tick-data-replay-engine"]:
        failures.append(f"unexpected third-party module dependencies: {modules}")

    packages = subprocess.check_output(
        [go_bin, "list", "-deps", "-f", "{{if .Standard}}{{.ImportPath}}{{end}}", "./cmd/replay"],
        cwd=ROOT,
        text=True,
    ).splitlines()
    if any(p == "net" or p.startswith("net/") for p in packages):
        failures.append("network transport dependency imported in offline replay executable")

    go_version = subprocess.check_output([go_bin, "env", "GOVERSION"], cwd=ROOT, text=True).strip()
    advisories = json.loads((ROOT / "scripts/go-advisories.json").read_text(encoding="utf-8"))
    m = re.fullmatch(r"go1\.27\.(\d+)", go_version)
    if not m:
        failures.append(f"Go release {go_version} outside pinned advisory series go1.27.x")
    else:
        patch = int(m.group(1))
        for item in advisories.get("fixes", []):
            req = int(item["fixed"].split(".")[-1])
            if patch < req:
                failures.append(f"{item['id']} requires {item['fixed']}, found {go_version}")

    scanned = 0
    for path in walk_files(ROOT):
        scanned += 1
        rel = str(path.relative_to(ROOT))
        if path.name == ".env":
            failures.append(f"committed .env file: {rel}")
            continue
        if path.suffix == ".trec":
            continue
        raw = path.read_bytes()
        for pat in SECRET_PATTERNS:
            if re.search(pat, raw):
                # Allow the pattern definition itself inside scripts/security.py and unit tests referencing synthetic redaction probes.
                if rel in {"scripts/security.py", "internal/domain/domain_test.go"}:
                    continue
                failures.append(f"possible secret material in {rel}")
                break

    manifests_checked = check_committed_fixtures(failures)

    summary = {
        "snapshot_checked": advisories.get("checked"),
        "go_version": go_version,
        "third_party_modules": max(0, len(modules) - 1),
        "network_free_binary": not any(p == "net" or p.startswith("net/") for p in packages),
        "files_scanned": scanned,
        "manifests_verified_synthetic": manifests_checked,
        "failures": failures,
    }
    print(json.dumps(summary, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "go"))
