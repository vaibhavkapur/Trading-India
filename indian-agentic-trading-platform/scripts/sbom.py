#!/usr/bin/env python3
"""Software bill of materials (CycloneDX 1.5 JSON) for the flagship. Writes reports/sbom.cdx.json.

Offline: reads go.mod/go.sum through `go list`, web/package-lock.json, component-lock.json and, when `make setup` has
built them, the isolated Python environments of the sibling components under .build/. Nothing is fetched.

What it is not: a vulnerability scan. No advisory database is consulted here (govulncheck and `npm audit` need the
network and are reported separately by `make security` when available).
"""
from __future__ import annotations

import base64
import datetime
import json
import pathlib
import subprocess
import sys
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]


def go_modules() -> list:
    cp = subprocess.run(["go", "list", "-m", "-json", "all"], cwd=ROOT, capture_output=True, text=True, env=None)
    if cp.returncode != 0:
        raise SystemExit("go list failed: " + cp.stderr[-400:])
    sums = {}
    for line in (ROOT / "go.sum").read_text().splitlines():
        parts = line.split()
        if len(parts) == 3 and not parts[1].endswith("/go.mod"):
            sums[(parts[0], parts[1])] = parts[2]
    out, dec, text, i = [], json.JSONDecoder(), cp.stdout, 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        m, i = dec.raw_decode(text, i)
        if m.get("Main"):
            continue
        comp = {"type": "library", "bom-ref": "pkg:golang/%s@%s" % (m["Path"], m["Version"]), "name": m["Path"], "version": m["Version"],
                "purl": "pkg:golang/%s@%s" % (m["Path"], m["Version"]), "scope": "optional" if m.get("Indirect") else "required",
                "properties": [{"name": "iatp:ecosystem", "value": "go"}, {"name": "iatp:indirect", "value": str(bool(m.get("Indirect"))).lower()}]}
        h1 = sums.get((m["Path"], m["Version"]))
        if h1 and h1.startswith("h1:"):
            comp["hashes"] = [{"alg": "SHA-256", "content": base64.b64decode(h1[3:]).hex()}]
            comp["properties"].append({"name": "iatp:hash_kind", "value": "go.sum h1 (module directory hash, not an archive digest)"})
        out.append(comp)
    return out


def npm_packages() -> list:
    lock = ROOT / "web" / "package-lock.json"
    if not lock.exists():
        return []
    out = []
    for path, p in sorted(json.loads(lock.read_text())["packages"].items()):
        if not path or "version" not in p:
            continue
        name = path.split("node_modules/")[-1]
        comp = {"type": "library", "bom-ref": "pkg:npm/%s@%s" % (name.replace("@", "%40"), p["version"]), "name": name, "version": p["version"],
                "purl": "pkg:npm/%s@%s" % (name.replace("@", "%40"), p["version"]), "scope": "excluded" if p.get("dev") else "required",
                "properties": [{"name": "iatp:ecosystem", "value": "npm"}, {"name": "iatp:build_time_only", "value": str(bool(p.get("dev"))).lower()}]}
        integ = p.get("integrity", "")
        if integ.startswith("sha512-"):
            comp["hashes"] = [{"alg": "SHA-512", "content": base64.b64decode(integ[7:]).hex()}]
        if isinstance(p.get("license"), str):
            comp["licenses"] = [{"license": {"name": p["license"]}}]
        out.append(comp)
    return out


def sibling_components() -> list:
    lock = ROOT / "component-lock.json"
    if not lock.exists():
        return []
    doc = json.loads(lock.read_text())
    return [{"type": "application", "bom-ref": "sibling/" + c["name"], "name": c["name"], "version": c["tree_hash"],
             "description": "Trading-India sibling component, called through its adapter; built from source, not vendored",
             "properties": [{"name": "iatp:ecosystem", "value": "sibling"}, {"name": "iatp:source_revision", "value": doc["source_revision"]},
                            {"name": "iatp:git_tree_hash", "value": c["tree_hash"]}, {"name": "iatp:licence_file", "value": c["license"]},
                            {"name": "iatp:runtime", "value": c["runtime"]["language"] + " " + c["runtime"]["version_pin"]}]} for c in doc["components"]]


def sibling_python_envs() -> tuple:
    out, envs = [], []
    for py in sorted((ROOT / ".build").glob("*/venv/bin/python")):
        owner = py.parents[2].name
        cp = subprocess.run([str(py), "-I", "-m", "pip", "list", "--format", "json", "--disable-pip-version-check"], capture_output=True, text=True)
        if cp.returncode != 0:
            continue
        envs.append(owner)
        for p in json.loads(cp.stdout):
            if p["name"] in ("pip", "setuptools", "wheel"):
                continue
            out.append({"type": "library", "bom-ref": "pkg:pypi/%s@%s?env=%s" % (p["name"].lower(), p["version"], owner), "name": p["name"], "version": p["version"],
                        "purl": "pkg:pypi/%s@%s" % (p["name"].lower(), p["version"]),
                        "properties": [{"name": "iatp:ecosystem", "value": "pypi"}, {"name": "iatp:installed_for_sibling", "value": owner}]})
    return out, envs


def main() -> int:
    go, npm, sib = go_modules(), npm_packages(), sibling_components()
    py, envs = sibling_python_envs()
    bom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "serialNumber": "urn:uuid:" + str(uuid.uuid4()), "version": 1,
           "metadata": {"timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "tools": [{"name": "scripts/sbom.py"}],
                        "component": {"type": "application", "bom-ref": "iatp", "name": "indian-agentic-trading-platform",
                                      "description": "Fixture-mode integration project. The flagship's own Python code uses the standard library only."},
                        "properties": [{"name": "iatp:vulnerability_scan", "value": "not performed by this tool"},
                                       {"name": "iatp:sibling_python_envs_inventoried", "value": ", ".join(envs) or "none (run `make setup` first)"}]},
           "components": go + npm + sib + py}
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "sbom.cdx.json").write_text(json.dumps(bom, indent=1) + "\n")
    summary = {"go_modules": len(go), "npm_packages": len(npm), "npm_runtime": sum(1 for c in npm if c["scope"] == "required"),
               "sibling_components": len(sib), "sibling_python_packages": len(py), "sibling_python_envs": envs}
    (ROOT / "reports" / "sbom-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print("sbom: %(go_modules)d Go modules, %(npm_packages)d npm packages (%(npm_runtime)d shipped to the browser), %(sibling_components)d sibling components, "
          "%(sibling_python_packages)d Python packages in sibling environments -> reports/sbom.cdx.json" % summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
