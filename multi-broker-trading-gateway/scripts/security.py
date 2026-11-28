"""Offline module-range / secret scan. Refresh with a Go vulndb.zip as argument."""
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "scripts" / "advisories.json"
VENDOR = ROOT / "vendor"


def dependencies():
    locks = re.findall(r"^# (\S+) v(\S+)$", (VENDOR / "modules.txt").read_text(), re.M)
    version = subprocess.check_output(
        [os.environ.get("GO", "go"), "env", "GOVERSION"], text=True
    ).strip().removeprefix("go")
    return dict(locks, stdlib=version, toolchain=version)


def refresh(archive, modules):
    with zipfile.ZipFile(archive) as db:
        data = {"source": "https://vuln.go.dev/vulndb.zip",
                "modified": json.loads(db.read("index/db.json"))["modified"],
                "modules": {name: {} for name in modules}}
        for name in db.namelist():
            if not name.startswith("ID/") or not name.endswith(".json"):
                continue
            record = json.loads(db.read(name))
            if record.get("withdrawn"):
                continue
            for affected in record["affected"]:
                module = affected["package"]["name"]
                if module not in modules:
                    continue
                ranges = [r["events"] for r in affected.get("ranges", []) if r["type"] == "SEMVER"]
                if not ranges:
                    raise ValueError("inspect unversioned advisory " + record["id"])
                data["modules"][module].setdefault(record["id"], []).extend(ranges)
        SNAPSHOT.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n")


def version_key(value):
    main, _, pre = value.removeprefix("v").partition("-")
    nums = [int(n) for n in main.split(".")]
    parts = tuple((0, int(p)) if p.isdigit() else (1, p) for p in pre.split("."))
    return (*((nums + [0, 0])[:3]), not bool(pre), parts)


def affected_by(version, events):
    affected = False
    for event in events:
        kind, threshold = next(iter(event.items()))
        if kind not in ("fixed", "introduced"):
            raise ValueError("unsupported OSV range " + kind)
        if version >= version_key(threshold):
            affected = kind == "introduced"
    return affected


def vendor_hash():
    h = hashlib.sha256()
    for path in sorted(p for p in VENDOR.rglob("*") if p.is_file()):
        h.update(path.relative_to(VENDOR).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def main():
    modules = dependencies()
    if len(sys.argv) == 2:
        refresh(sys.argv[1], modules)
        return
    db = json.loads(SNAPSHOT.read_text())
    findings = []
    if vendor_hash() != (ROOT / "scripts/vendor.sha256").read_text().strip():
        findings.append("vendored files differ from reviewed module pins")
    for name, version in modules.items():
        for advisory, ranges in db["modules"][name].items():
            if any(affected_by(version_key(version), span) for span in ranges):
                findings.append(f"{name} {version}: {advisory}")
    secrets = re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[a-zA-Z0-9]{30,}|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{8,}")
    assignments = re.compile(rb"(?im)^\s*(?:[A-Z0-9_]*(?:TOKEN|API_KEY|SECRET|PASSWORD))\s*=\s*[^\s#]{6,}\s*$")
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(p in {".git", ".state", "bin", "vendor", ".cache", "__pycache__"} for p in path.relative_to(ROOT).parts):
            continue
        content = path.read_bytes()
        if secrets.search(content) or assignments.search(content):
            findings.append(f"possible secret in {path.relative_to(ROOT)}")
    if findings:
        sys.exit("\n".join(findings))
    print(f"Offline checks passed for {len(modules)} module/toolchain versions, vendor integrity and secret patterns. Advisory snapshot {db['modified']}.")


if __name__ == "__main__":
    main()
