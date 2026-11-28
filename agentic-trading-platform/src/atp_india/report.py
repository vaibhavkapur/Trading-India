"""Run every offline check and export the results.

    python -m atp_india.report [--output-dir reports] [--skip-bench]

Each check is one ``make`` target, so this report cannot drift from what a
developer or CI runs by hand. The targets run one after another; their exit
status, duration and last lines of output are recorded, together with the
machine-readable artefacts they write (evaluation report, demo transcript,
performance report, secret scan).

Outputs: ``validation-report.json`` and ``validation-report.md``.

Exit status is 0 only if every check passed. A check that could not run is
reported as such and counts as a failure: a report must not read as green
because something was skipped.

The report is redacted: absolute paths under the project are made relative,
the home directory is replaced, and the finished text is run through the
project's secret scanner before it is written.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

# (id, make target, what it shows)
CHECKS: list[tuple[str, str, str]] = [
    ("lint-go", "lint-go", "gofmt, go vet and go mod verify on the policy gate"),
    ("lint-python", "lint-python", "ruff format check, ruff lint (incl. bandit rules) and mypy --strict"),
    ("lint-web", "lint-web", "TypeScript type check of the approval console"),
    ("secrets", "secrets", "offline secret scan of the working tree, generated reports included"),
    ("test-go", "test-go", "Go unit, contract and in-process scenario tests with the race detector"),
    ("test-python", "test-python", "Python unit and contract tests (no processes started)"),
    ("test-web", "test-web", "approval console unit tests"),
    (
        "integration-test",
        "integration-test",
        "Python against a real gate process: integration and scenario tests",
    ),
    ("eval", "eval", "prompt-injection, stale-data and approval-replay evaluation suite"),
    ("demo", "demo", "the six required scenarios walked end to end"),
    ("bench", "bench", "latency measurements on the documented workload"),
]

NOT_VERIFIED = [
    "No live or broker-sandbox order has been placed. The only execution venue is the simulated paper venue inside "
    "the gate, in fixture mode, with synthetic instruments, quotes and holdings.",
    "The LLM planner path (LLMPlanner with OpenAICompatibleClient) is tested against scripted model output only. "
    "It has not been run against a real model endpoint.",
    "Dependency vulnerability audits (`make security`: pip-audit, govulncheck, npm audit) need the network and are "
    "not part of this offline report. The last manual run and its open findings (Go standard-library advisories "
    "that need a newer Go toolchain) are recorded in docs/assumptions.md under 'Dependency audits'.",
    "The prerequisite projects named in the plan are not integrated. Their roles are filled by fixture contracts "
    "inside the gate, and compatibility with their real interfaces has not been checked.",
    "Regulatory, exchange-session, lot/tick and fee assumptions are this project's own model. The fee schedule is "
    "synthetic and the cited SEBI/NSE sources are recorded as unverified in config/policy.v1.json.",
    "Performance figures are from one machine over loopback against a simulated venue; they say nothing about a "
    "broker, an exchange or production load.",
    "The secret scan is pattern matching over the working tree. It is not a proof of absence and does not read "
    "git history.",
]

TREE_PATHS = [
    "src",
    "gate",
    "tests",
    "scripts",
    "config",
    "fixtures",
    "web/src",
    "Makefile",
    "pyproject.toml",
    "uv.lock",
]
TREE_SKIP = {"__pycache__", "node_modules", "dist", ".pytest_cache"}
PYTEST_SUMMARY = re.compile(r"(\d+) passed(?:, (\d+) skipped)?")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def load_secret_scan() -> ModuleType:
    spec = importlib.util.spec_from_file_location("secret_scan", ROOT / "scripts" / "secret_scan.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("scripts/secret_scan.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules["secret_scan"] = module
    spec.loader.exec_module(module)
    return module


def redact(text: str) -> str:
    """Remove machine-specific paths. Credentials never reach here; the scanner checks that."""
    text = ANSI.sub("", text)
    text = text.replace(str(ROOT) + os.sep, "").replace(str(ROOT), ".")
    home = str(Path.home())
    if home and home != os.sep:
        text = text.replace(home, "~")
    return re.sub(r"/(?:private/)?(?:var/folders|tmp)/[^\s'\":]+", "<tmp>", text)


def tree_digest() -> dict[str, Any]:
    """A digest of the files that were validated, so a report can be tied to a tree."""
    digest = hashlib.sha256()
    count = 0
    for entry in TREE_PATHS:
        path = ROOT / entry
        files = (
            [path]
            if path.is_file()
            else sorted(p for p in path.rglob("*") if p.is_file())
            if path.is_dir()
            else []
        )
        for file in files:
            if TREE_SKIP & set(file.relative_to(ROOT).parts):
                continue
            digest.update(file.relative_to(ROOT).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
            count += 1
    return {
        "algorithm": "sha256 over (relative path, sha256 of content) of each file",
        "files": count,
        "digest": digest.hexdigest(),
    }


def tool_version(command: list[str]) -> str | None:
    executable = shutil.which(command[0])
    if executable is None:
        return None
    try:
        out = subprocess.run(
            [executable, *command[1:]], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (out.stdout or out.stderr).strip().splitlines()
    return lines[0] if lines else None


def git_revision() -> str:
    git = shutil.which("git")
    if git is None:
        return "git not available"
    out = subprocess.run(
        [git, "-C", str(ROOT), "rev-parse", "--show-toplevel", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = out.stdout.split()
    if out.returncode != 0 or len(lines) != 2 or Path(lines[0]).resolve() != ROOT:
        return "not a git repository of its own; see tree digest"
    dirty = subprocess.run(
        [git, "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True, check=False
    )
    return lines[1] + (" (with uncommitted changes)" if dirty.stdout.strip() else "")


def run_check(check_id: str, target: str, purpose: str, timeout: int) -> dict[str, Any]:
    make = shutil.which("make")
    if make is None:
        return {
            "id": check_id,
            "purpose": purpose,
            "status": "could_not_run",
            "detail": "make is not on PATH",
        }
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            [make, "--no-print-directory", target],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        code, output = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        code, output = -1, f"timed out after {timeout} s\n{partial}"
    duration = round(time.perf_counter() - start, 2)
    lines = [line for line in redact(output).splitlines() if line.strip()]
    result: dict[str, Any] = {
        "id": check_id,
        "command": f"make {target}",
        "purpose": purpose,
        "status": "passed" if code == 0 else "failed",
        "exit_code": code,
        "duration_s": duration,
        "output_tail": lines[-(6 if code == 0 else 40) :],
    }
    counts = summarise_output(check_id, output)
    if counts:
        result["counts"] = counts
    return result


def summarise_output(check_id: str, output: str) -> dict[str, Any]:
    if check_id in {"test-python", "integration-test"}:
        match = PYTEST_SUMMARY.search(output)
        if match:
            return {"tests_passed": int(match.group(1)), "tests_skipped": int(match.group(2) or 0)}
    if check_id == "test-go":
        ok = len(re.findall(r"^ok\s", output, re.MULTILINE))
        failed = len(re.findall(r"^(?:FAIL|---\sFAIL)", output, re.MULTILINE))
        return {"packages_passed": ok, "failures": failed}
    if check_id == "test-web":
        match = re.search(r"Tests\s+(\d+) passed", ANSI.sub("", output))
        if match:
            return {"tests_passed": int(match.group(1))}
    return {}


def read_json(path: Path, newer_than: float) -> dict[str, Any] | None:
    """An artefact counts only if this run wrote it."""
    if not path.is_file() or path.stat().st_mtime < newer_than:
        return None
    try:
        data = json.loads(path.read_text())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def collect_artefacts(out_dir: Path, started: float) -> dict[str, Any]:
    artefacts: dict[str, Any] = {}
    evals = read_json(out_dir / "eval-report.json", started)
    if evals:
        artefacts["evaluation"] = {
            "file": "eval-report.json",
            "summary": evals["summary"],
            "requirements": {
                key: {**entry, "case_ids": [r["id"] for r in evals["results"] if key in r["requirements"]]}
                for key, entry in evals["requirements"].items()
            },
        }
    demo = read_json(out_dir / "demo-transcript.json", started)
    if demo:
        artefacts["demo"] = {"file": "demo-transcript.json", "summary": demo["summary"]}
    perf = read_json(out_dir / "perf-report.json", started)
    if perf:
        artefacts["performance"] = {
            "file": "perf-report.json",
            "environment": perf["environment"],
            "operations": perf["end_to_end"]["operations"],
            "targets": perf["targets"],
            "concurrent_quote_reads": perf["end_to_end"]["concurrent_quote_reads"],
            "go_benchmarks": perf["go_benchmarks"],
            "limits": perf["limits"],
        }
    scan = read_json(out_dir / "secret-scan.json", started)
    if scan:
        artefacts["secret_scan"] = {
            "file": "secret-scan.json",
            "files_scanned": scan["files_scanned"],
            "findings": len(scan["findings"]),
        }
    mutation = out_dir / "mutation-report.json"
    if mutation.is_file():
        try:
            data = json.loads(mutation.read_text())
            artefacts["mutation"] = {
                "file": "mutation-report.json",
                "note": "produced by a separate `make mutation` run, not by this report",
                "generated_before_this_run": mutation.stat().st_mtime < started,
                "summary": {
                    key: data.get(key)
                    for key in ("total", "killed", "survived", "not_applied", "build_failed")
                },
                "suites": data.get("suites"),
            }
        except ValueError:
            pass
    return artefacts


def collect_assumptions() -> dict[str, Any]:
    """The configuration this run used and what it says about itself.

    Read from the versioned config files, so the report states the same
    "verified" flags and limits the gate enforced, not a copy of them.
    """

    def load(name: str) -> tuple[dict[str, Any], str]:
        raw = (ROOT / "config" / name).read_bytes()
        return json.loads(raw), "sha256:" + hashlib.sha256(raw).hexdigest()

    policy, policy_digest = load("policy.v1.json")
    fees, fees_digest = load("fees.synthetic.v1.json")
    doc = ROOT / "docs" / "assumptions.md"
    return {
        "document": {
            "file": "docs/assumptions.md",
            "digest": "sha256:" + hashlib.sha256(doc.read_bytes()).hexdigest() if doc.is_file() else None,
        },
        "policy": {
            "file": "config/policy.v1.json",
            "file_digest": policy_digest,
            "policy_id": policy["policy_id"],
            "version": policy["version"],
            "allowed_modes": policy["allowed_modes"],
            "limits": policy["limits"],
            "freshness": policy["freshness"],
            "session_verified": policy["session"]["verified"],
            "session_note": policy["session"]["note"],
            "compliance_verified": policy["compliance"]["verified"],
            "compliance_note": policy["compliance"]["note"],
            "compliance_source_urls": policy["compliance"]["source_urls"],
        },
        "fee_schedule": {
            "file": "config/fees.synthetic.v1.json",
            "file_digest": fees_digest,
            "schedule_id": fees["schedule_id"],
            "version": fees["version"],
            "synthetic": fees["synthetic"],
            "note": fees["note"],
        },
        "broker_checks": "not performed: this build has no broker, sandbox or live adapter",
    }


def render_markdown(report: dict[str, Any]) -> str:
    env = report["environment"]
    out = [
        "# Validation report",
        "",
        f"**Result: {report['result'].upper()}** — {report['summary']['passed']} of {report['summary']['checks']} checks passed.",
        "",
        "Generated by `make report`. Every check ran offline, in fixture mode, on synthetic data.",
        "No broker, exchange or model endpoint was contacted, and no real order can be placed by this code.",
        "",
        f"- Generated (UTC): {report['generated_at_utc']}",
        f"- Source revision: {report['source']['revision']}",
        f"- Tree digest: `sha256:{report['source']['tree']['digest']}` over {report['source']['tree']['files']} files",
        f"- Platform: {env['platform']} ({env['cpu_count']} CPUs)",
        f"- Toolchain: Python {env['python']}; {env['go'] or 'Go not found'}; node {env['node'] or 'not found'}",
        "",
        "## Checks",
        "",
        "| Check | Result | Time | What it covers | Counts |",
        "| --- | --- | ---: | --- | --- |",
    ]
    for c in report["checks"]:
        counts = ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in c.get("counts", {}).items())
        out.append(
            f"| `{c.get('command', c['id'])}` | {c['status']} | {c.get('duration_s', '-')} s | {c['purpose']} | {counts} |"
        )
    failed = [c for c in report["checks"] if c["status"] != "passed"]
    for c in failed:
        out += [
            "",
            f"### {c['id']}: {c['status']}",
            "",
            "```text",
            *c.get("output_tail", [c.get("detail", "")]),
            "```",
        ]

    evaluation = report["artefacts"].get("evaluation")
    out += ["", "## Required scenarios", ""]
    if evaluation:
        s = evaluation["summary"]
        out += [
            f"{s['passed']} of {s['cases']} evaluation cases passed, making {s['checks']} individual assertions "
            "against a real gate process. Full detail is in `eval-report.json`.",
            "",
            "| Requirement | Satisfied | Cases | Assertions |",
            "| --- | --- | ---: | ---: |",
        ]
        for key, entry in evaluation["requirements"].items():
            out.append(
                f"| {key}: {entry['title']} | {'yes' if entry['satisfied'] else '**no**'} | "
                f"{entry['passed']}/{entry['cases']} | {entry['checks']} |"
            )
    else:
        out.append("The evaluation suite did not produce a report in this run.")
    demo = report["artefacts"].get("demo")
    if demo:
        out += [
            "",
            f"Demo: {demo['summary']['ok']} of {demo['summary']['steps']} steps behaved as expected (`demo-transcript.json`).",
        ]

    perf = report["artefacts"].get("performance")
    out += ["", "## Measured performance", ""]
    if perf:
        out += [
            f"Environment: {perf['environment']['gate']}; client: {perf['environment']['client']}.",
            f"Limits: {perf['limits']}. The workload is described in `perf-report.json`.",
            "",
            "| Operation | Samples | p50 ms | p95 ms | p95 target ms | p99 ms | max ms |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        targets = perf["targets"]["operations"]
        for name, s in perf["operations"].items():
            target = targets.get(name)
            shown = (
                "none"
                if target is None
                else f"{target['p95_target_ms']}{'' if target['met'] else ' (missed)'}"
            )
            out.append(
                f"| {name} | {s['samples']} | {s['p50_ms']} | {s['p95_ms']} | {shown} | {s['p99_ms']} | {s['max_ms']} |"
            )
        out += ["", f"Targets: {perf['targets']['basis']}."]
        c = perf["concurrent_quote_reads"]
        out += [
            "",
            f"Concurrent quote reads: {c['threads']} threads, {c['requests']} requests, {c['requests_per_second']} requests/s, p95 {c['p95_ms']} ms.",
        ]
        go = perf["go_benchmarks"]
        if go["status"] == "ok":
            out += ["", "| Go benchmark | ns/op | allocs/op |", "| --- | ---: | ---: |"]
            out += [
                f"| {name} | {b['ns_per_op']} | {b['allocs_per_op']} |"
                for name, b in go["benchmarks"].items()
            ]
        else:
            out += ["", f"Go benchmarks: {go['status']} ({go.get('reason', 'no reason recorded')})."]
    else:
        out.append("No performance measurements were taken in this run.")

    scan = report["artefacts"].get("secret_scan")
    mutation = report["artefacts"].get("mutation")
    out += ["", "## Other evidence", ""]
    if scan:
        out.append(f"- Secret scan: {scan['findings']} findings in {scan['files_scanned']} files.")
    out.append(f"- This report, scanned before writing: {report['self_scan']}.")
    if mutation:
        out.append(
            f"- Mutation testing (separate run, not part of this report): {json.dumps(mutation['summary'])}."
        )
    else:
        out.append(
            "- Mutation testing: no `mutation-report.json` present; run `make mutation` to produce one."
        )

    assumed = report["assumptions"]
    policy, fees = assumed["policy"], assumed["fee_schedule"]
    out += ["", "## Configuration and assumptions", ""]
    out += [
        f"- Policy `{policy['policy_id']}` version {policy['version']} (`{policy['file']}`): "
        f"session rules verified: {str(policy['session_verified']).lower()}; "
        f"regulatory model verified: {str(policy['compliance_verified']).lower()}.",
        f"- Fee schedule `{fees['schedule_id']}` version {fees['version']} (`{fees['file']}`): "
        f"synthetic: {str(fees['synthetic']).lower()}.",
        f"- Broker checks: {assumed['broker_checks']}.",
        f"- Full list: `{assumed['document']['file']}`. Limits and notes are in `validation-report.json`.",
    ]

    out += ["", "## Not verified by this report", ""]
    out += [f"- {item}" for item in report["not_verified"]]
    out += ["", "## Reproduce", "", "```sh", "make setup    # once, needs network", "make report", "```", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports")
    parser.add_argument("--skip-bench", action="store_true", help="leave out the latency measurements")
    parser.add_argument("--timeout", type=int, default=900, help="seconds allowed per check")
    args = parser.parse_args(argv)
    out_dir = args.output_dir if args.output_dir.is_absolute() else ROOT / args.output_dir
    if out_dir.resolve() != (ROOT / "reports").resolve():
        parser.error("the make targets write to reports/; --output-dir must be that directory")
    out_dir.mkdir(parents=True, exist_ok=True)

    started = time.time()
    checks = []
    for check_id, target, purpose in CHECKS:
        if check_id == "bench" and args.skip_bench:
            continue
        print(f"running make {target} ...", flush=True)
        result = run_check(check_id, target, purpose, args.timeout)
        print(f"  {result['status']} in {result.get('duration_s', '?')} s", flush=True)
        checks.append(result)

    passed = sum(c["status"] == "passed" for c in checks)
    report: dict[str, Any] = {
        "schema_version": "1.0",
        "report": "atp-india-validation",
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "result": "passed" if passed == len(checks) else "failed",
        "summary": {"checks": len(checks), "passed": passed, "failed": len(checks) - passed},
        "mode": "fixture",
        "source": {"revision": git_revision(), "tree": tree_digest()},
        "environment": {
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
            "go": tool_version(["go", "version"]),
            "node": tool_version(["node", "--version"]),
        },
        "checks": checks,
        "artefacts": collect_artefacts(out_dir, started),
        "skipped": ["bench"] if args.skip_bench else [],
        "assumptions": collect_assumptions(),
        "not_verified": NOT_VERIFIED,
        "self_scan": "pending",
    }
    if report["result"] == "passed":
        missing = [name for name in ("evaluation", "demo", "secret_scan") if name not in report["artefacts"]]
        if missing:
            report["result"] = "failed"
            report["summary"]["missing_artefacts"] = missing

    scanner = load_secret_scan()
    findings = scanner.scan_text(
        "validation-report", redact(json.dumps(report, indent=2, ensure_ascii=False))
    )
    report["self_scan"] = "clean" if not findings else f"{len(findings)} finding(s); report withheld"
    if findings:
        for f in findings:
            print(f"validation report line {f.line}: {f.rule}: {f.excerpt}", file=sys.stderr)
        print(
            "the report contains something that looks like a credential; nothing was written", file=sys.stderr
        )
        return 1

    (out_dir / "validation-report.json").write_text(
        redact(json.dumps(report, indent=2, ensure_ascii=False)) + "\n"
    )
    (out_dir / "validation-report.md").write_text(redact(render_markdown(report)))
    print(f"\n{report['result'].upper()}: {passed}/{len(checks)} checks passed")
    print(f"reports written to {out_dir.relative_to(ROOT)}/validation-report.json and .md")
    return 0 if report["result"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
