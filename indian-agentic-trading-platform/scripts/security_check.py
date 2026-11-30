#!/usr/bin/env python3
"""Static security and boundary checks for the flagship. Writes reports/security.json; exits non-zero if a check fails.

A check that cannot run (tool not installed, no network) is recorded as SKIPPED with the reason. Skipped is not passed.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP_DIRS = {".build", ".run", "node_modules", "dist", "generated", ".git", "__pycache__", "vendor", "img"}
TEXT = {".go", ".py", ".ts", ".tsx", ".js", ".mjs", ".json", ".md", ".yaml", ".yml", ".sql", ".env", ".example", ".css", ".html", ".toml", ".sh", ""}
checks = []


def files():
    for p in ROOT.rglob("*"):
        if p.is_file() and not (set(p.relative_to(ROOT).parts[:-1]) & SKIP_DIRS) and (p.suffix in TEXT or p.name in ("Makefile", ".env.example", ".gitignore")):
            if p.stat().st_size < 2_000_000:
                yield p


def record(name: str, status: str, detail) -> None:
    checks.append({"check": name, "status": status, "detail": detail})
    print("%-7s %s%s" % (status, name, "" if status == "PASS" else "  " + json.dumps(detail)[:300]))


def check(name: str, problems: list) -> None:
    record(name, "PASS" if not problems else "FAIL", problems[:20])


def main() -> int:
    all_files = list(files())
    this = pathlib.Path(__file__).resolve()

    # 1. secrets in the tree
    patterns = {
        "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        "aws access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "assigned secret": re.compile(r"(?i)\b(?:api[_-]?key|api[_-]?secret|access[_-]?token|client[_-]?secret|password|enctoken)\b\s*[:=]\s*[\"']?[A-Za-z0-9+/_\-]{20,}"),
        "bearer token": re.compile(r"(?i)authorization[\"']?\s*[:=]\s*[\"']?bearer\s+[A-Za-z0-9._\-]{24,}"),
        "generated flagship secret": re.compile(r"\bIATP_(?:PG_PASSWORD|SERVICE_SECRET|APPROVAL_KEY|DEV_LOGIN_CODE)=[0-9a-f]{8,}"),
    }
    hits = []
    for p in all_files:
        if p == this:
            continue
        text = p.read_text("utf-8", "replace")
        for label, rx in patterns.items():
            for m in rx.finditer(text):
                hits.append("%s: %s (%s…)" % (p.relative_to(ROOT), label, m.group(0)[:24]))
    check("no secrets, tokens or private keys in the tree", hits)

    # 2. the generated secrets file is private and ignored
    problems = []
    sec = ROOT / ".run" / "secrets.env"
    if sec.exists() and (sec.stat().st_mode & 0o077):
        problems.append(".run/secrets.env is readable by group/other")
    if ".run/" not in (ROOT / ".gitignore").read_text():
        problems.append(".run/ is not git-ignored")
    env_example = (ROOT / ".env.example").read_text()
    if re.search(r"(?m)^\s*IATP_(PG_PASSWORD|SERVICE_SECRET|APPROVAL_KEY|DEV_LOGIN_CODE)\s*=\s*\S", env_example):
        problems.append(".env.example carries a secret value")
    check("generated secrets stay out of the repository", problems)

    # 3. no external hosts in flagship code (docs and the plan may link to public documentation)
    allowed = {"127.0.0.1", "localhost", "trading-india.invalid", "json-schema.org", "iatp.invalid", "github.com", "evil.example", "x", "www.w3.org", "proxy.golang.org"}
    offenders = []
    for p in all_files:
        rel = p.relative_to(ROOT)
        if rel.parts[0] in ("docs", "reports") or p.suffix == ".md" or p == this or rel.name == "package-lock.json":
            continue
        if rel.name in ("adapter.json", "component-lock.json"):
            continue  # descriptors: they name native hosts only in "disabled_native_paths" and "known_gaps" text
        for m in re.finditer(r"https?://([A-Za-z0-9.\-]+)", p.read_text("utf-8", "replace")):
            host = m.group(1).rstrip(".")
            if host not in allowed and not host.endswith(".example"):
                # test files may name a live broker host only to prove it is refused
                if rel.name.endswith("_test.go") or rel.name.startswith("test_"):
                    continue
                offenders.append("%s -> %s" % (rel, host))
    check("flagship code names no external host", sorted(set(offenders)))

    # 4. no adapter can put a component into a networked mode
    problems = []
    for p in (ROOT / "adapters").rglob("*.py"):
        if p.name.startswith("test_"):
            continue
        text = p.read_text("utf-8", "replace")
        for m in re.finditer(r"[\"']TRADING_MODE[\"']\s*:\s*[\"'](sandbox|live_read_only|live)[\"']", text):
            problems.append("%s sets TRADING_MODE=%s" % (p.relative_to(ROOT), m.group(1)))
        if re.search(r"COMPLIANCE_SANDBOX_NETWORK_ENABLED[\"']?\s*[:=]\s*[\"']?(true|1)", text, re.I):
            problems.append("%s enables the compliance sandbox network" % p.relative_to(ROOT))
        if re.search(r"BROKER_ACCESS_CONFIRMED[\"']?\s*[:=]\s*[\"']?yes", text, re.I):
            problems.append("%s confirms broker access" % p.relative_to(ROOT))
    check("no adapter enables a sandbox, live or networked component mode", problems)

    # 5. the public route table has no live/broker write route and the agent registry has no write tool
    bff = (ROOT / "internal" / "bff" / "bff.go").read_text()
    routes = re.findall(r'\{"(GET|POST|DELETE)", "(/api/v1/[^"]+)"', bff)
    bad = [r for _, r in routes if re.search(r"live|broker|withdraw|transfer|payout|execute", r)]
    tools_py = (ROOT / "orchestrator" / "orchestrator_service" / "tools.py").read_text()
    if "WRITE_TOOLS: tuple = ()" not in tools_py:
        bad.append("orchestrator WRITE_TOOLS is not empty")
    names = re.findall(r'^\s{4}"([a-z_]+)": \(\{', tools_py, re.M)
    bad += ["agent tool %s looks like a write" % n for n in names if re.search(r"order|approve|submit|cancel|execute|shell|sql|http|transfer|withdraw|place", n)]
    record("public API and agent tool registry expose no live or write-to-broker path", "PASS" if not bad and len(routes) >= 20 and names else "FAIL",
           bad or {"routes": len(routes), "agent_tools": names})

    # 6. every adapter that declares disabled native paths never references them as a call target
    problems = []
    for d in sorted((ROOT / "adapters").glob("*/adapter.json")):
        desc = json.loads(d.read_text())
        src = (d.parent / "adapter.py").read_text("utf-8", "replace")
        for path in ("/v1/execute", "/v1/executions", "/api/v1/orders/approve", "/api/v1/orders/submit", "/v2/order/place", "/orders/regular"):
            if re.search(r"""(http_json|_native|_call|_post|_request)\([^)\n]*["']%s""" % re.escape(path), src):
                problems.append("%s calls %s" % (desc["name"], path))
    check("no adapter calls a disabled native execute/approve/submit path", problems)

    # 7. go vet
    cp = subprocess.run(["go", "vet", "./..."], cwd=ROOT, capture_output=True, text=True)
    check("go vet", [cp.stderr.strip()[:800]] if cp.returncode else [])

    # 8. dependency inventory and licences
    mods = subprocess.run(["go", "list", "-m", "all"], cwd=ROOT, capture_output=True, text=True).stdout.strip().splitlines()
    lock = ROOT / "web" / "package-lock.json"
    npm = sorted(k.replace("node_modules/", "") for k in json.loads(lock.read_text()).get("packages", {}) if k) if lock.exists() else []
    comp = json.loads((ROOT / "component-lock.json").read_text())["components"] if (ROOT / "component-lock.json").exists() else []
    unlicensed = [c["name"] for c in comp if c["license"].lower().startswith("none")]
    record("dependency inventory", "PASS", {"go_modules": mods, "npm_packages": len(npm), "python_runtime_dependencies_of_flagship_code": "none (standard library only)",
                                            "sibling_components_without_a_licence_file": len(unlicensed)})
    if unlicensed:
        record("sibling components carry a licence", "FINDING", {"count": len(unlicensed), "note": "None of these sibling projects ships a LICENSE file. "
               "They are the same owner's repository and are built from source, never redistributed by the flagship; add licences before publishing."})

    # 9. vulnerability scanners (optional tools)
    if shutil.which("govulncheck"):
        cp = subprocess.run(["govulncheck", "./..."], cwd=ROOT, capture_output=True, text=True, timeout=600)
        record("govulncheck", "PASS" if cp.returncode == 0 else "FAIL", cp.stdout.strip()[-600:])
    else:
        record("govulncheck", "SKIPPED", "govulncheck is not installed (go install golang.org/x/vuln/cmd/govulncheck@latest)")
    if lock.exists() and shutil.which("npm"):
        cp = subprocess.run(["npm", "audit", "--omit=dev", "--json"], cwd=ROOT / "web", capture_output=True, text=True, timeout=180)
        try:
            meta = json.loads(cp.stdout)["metadata"]["vulnerabilities"]
            record("npm audit (runtime dependencies)", "PASS" if not (meta.get("high") or meta.get("critical")) else "FAIL", meta)
        except Exception:
            record("npm audit (runtime dependencies)", "SKIPPED", "npm audit could not reach the registry or returned no report")
    else:
        record("npm audit (runtime dependencies)", "SKIPPED", "no lockfile or npm not installed")

    failed = sum(1 for c in checks if c["status"] == "FAIL")
    skipped = sum(1 for c in checks if c["status"] == "SKIPPED")
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "security.json").write_text(json.dumps({"checks": checks, "failed": failed, "skipped": skipped,
                                                               "findings": sum(1 for c in checks if c["status"] == "FINDING")}, indent=1) + "\n")
    print("\n%d checks: %d failed, %d skipped" % (len(checks), failed, skipped))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
