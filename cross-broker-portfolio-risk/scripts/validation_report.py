"""Build the artefacts behind ``make report``.

Writes into the output directory (default ``reports/``):

* ``risk_report.<scenario>.json``   machine-readable risk report per fixture scenario
* ``assumptions.json``              assumptions, configuration and stress library in force
* ``benchmark.json``                timing observations (see scripts/benchmark.py)
* ``validation_report.json``/``.md`` what was checked on this run and what was not

The validation report records only what this run observed. It is redacted:
no host name, home directory or other absolute path is written, and the
script fails if one slips through.

Exit status is 0 only if every check passed.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import io
import json
import platform
import re

# subprocess is used with fixed argument lists and never through a shell.
import subprocess  # nosec B404
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from cross_broker_risk import __version__  # noqa: E402
from cross_broker_risk.services.cli import build_engine, write_report  # noqa: E402
from cross_broker_risk.services.config import load_settings  # noqa: E402
from scripts import benchmark, generate_fixtures, secret_scan  # noqa: E402

REQUIRED_SCENARIOS = {
    1: "offsetting positions net only economically equivalent contracts",
    2: "gross exposure retained separately",
    3: "derivative multiplier correct",
    4: "stale price flagged",
    5: "missing broker makes aggregate partial",
    6: "shock results match fixtures",
}
SUITES = ("unit", "contract", "integration", "scenarios")
CODE_PATHS = ["src", "tests", "scripts"]

NOT_VERIFIED = [
    "No broker, exchange or market-data API was called. Broker payload shapes, quantity "
    "units, product/segment enums, rate limits and session rules are unverified; the "
    "snapshot contract is this project's own normalised format.",
    "Lot sizes, expiry dates and expiry time in the fixtures are synthetic. Real values "
    "must come from the exchange instrument master and circulars for the trade date.",
    "Option figures assume European exercise, no dividends and a configured flat "
    "risk-free rate. They were checked against an independent implementation of the "
    "same model, not against market or exchange-published values.",
    "Margin, pledge haircuts, corporate actions, currency and commodity segments, "
    "intraday product types and physical-settlement effects are not modelled.",
    "Dependency vulnerability status is not part of this offline report. `make audit` "
    "(pip-audit) needs network access; the most recent recorded run is in docs/runbook.md "
    "and lists open advisories that cannot be fixed on Python 3.9.",
    "Hosted CI was not run: the project directory is not a git repository.",
    "Timings are single-machine observations, not service-level targets.",
]

NOT_IMPLEMENTED = [
    "PostgreSQL persistence (the target stack lists it; the fixture-mode slice is "
    "stateless and stores nothing).",
    "Credentialed broker adapters and the paper, sandbox and live_read_only modes "
    "(they refuse to start with CAPABILITY_MISSING).",
    "The stretch goal: factor exposure and margin stress with separate account-level constraints.",
]


def _run(argv: list[str]) -> tuple[int, str]:
    # Every argv passed here is built from constants in this file.
    completed = subprocess.run(  # nosec B603
        argv, cwd=PROJECT_ROOT, capture_output=True, text=True, check=False
    )
    return completed.returncode, (completed.stdout + completed.stderr).strip()


def _last_line(output: str) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def tool_check(name: str, argv: list[str], scope: str) -> dict[str, Any]:
    code, output = _run([sys.executable, "-m", *argv])
    return {
        "check": name,
        "scope": scope,
        "passed": code == 0,
        "summary": _last_line(output) or ("no findings" if code == 0 else f"exit status {code}"),
    }


def lock_check() -> dict[str, Any]:
    """Installed distributions must match requirements.lock exactly."""
    pinned: dict[str, str] = {}
    for line in (PROJECT_ROOT / "requirements.lock").read_text("utf-8").splitlines():
        line = line.strip()
        if "==" in line and not line.startswith("#"):
            name, version = line.split("==", 1)
            pinned[re.sub(r"[-_.]+", "-", name).lower()] = version
    drift = []
    for name, version in sorted(pinned.items()):
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = "not installed"
        if installed != version:
            drift.append(f"{name}: locked {version}, found {installed}")
    return {
        "check": "dependency pins",
        "scope": f"{len(pinned)} pinned distributions in requirements.lock",
        "passed": not drift,
        "summary": "installed versions match the lock" if not drift else "; ".join(drift),
    }


def fixtures_check() -> dict[str, Any]:
    stale = [
        relative
        for relative, content in generate_fixtures.build_all().items()
        if not (PROJECT_ROOT / "fixtures" / relative).is_file()
        or (PROJECT_ROOT / "fixtures" / relative).read_text("utf-8") != content
    ]
    return {
        "check": "fixtures reproducible",
        "scope": "fixtures/ against scripts/generate_fixtures.py",
        "passed": not stale,
        "summary": "committed fixtures equal generator output" if not stale else ", ".join(stale),
    }


def secrets_check() -> dict[str, Any]:
    result = secret_scan.scan(PROJECT_ROOT)
    return {
        "check": "secret and private-data scan",
        "scope": f"{result['files_scanned']} project files",
        "passed": result["clean"],
        "summary": (
            f"{len(result['findings'])} finding(s); {result['content_hashes_ignored']} "
            "content hashes ignored (sha256, report ids, pinned commit)"
        ),
        "findings": result["findings"],
    }


class _Outcomes:
    """Collects one outcome per test without parsing terminal output."""

    def __init__(self) -> None:
        self.outcomes: dict[str, str] = {}

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "call" or report.outcome != "passed":
            previous = self.outcomes.get(report.nodeid)
            if previous in (None, "passed"):
                self.outcomes[report.nodeid] = report.outcome


def run_tests() -> tuple[dict[str, Any], dict[str, Any]]:
    collector = _Outcomes()
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        exit_code = int(
            pytest.main(
                ["-q", "-p", "no:cacheprovider", str(PROJECT_ROOT / "tests")], plugins=[collector]
            )
        )

    suites: dict[str, dict[str, int]] = {
        suite: {"passed": 0, "failed": 0, "skipped": 0} for suite in SUITES
    }
    for nodeid, outcome in collector.outcomes.items():
        suite = next((s for s in SUITES if f"tests/{s}/" in nodeid), None)
        if suite is not None:
            suites[suite][outcome if outcome in ("passed", "skipped") else "failed"] += 1

    scenarios: dict[str, Any] = {}
    for number, title in REQUIRED_SCENARIOS.items():
        tests = {
            nodeid.split("::")[-1]: outcome
            for nodeid, outcome in sorted(collector.outcomes.items())
            if f"::test_scenario_{number}_" in nodeid
        }
        scenarios[str(number)] = {
            "scenario": title,
            "passed": bool(tests) and all(outcome == "passed" for outcome in tests.values()),
            "assertions": tests,
        }

    total = {key: sum(suite[key] for suite in suites.values()) for key in ("passed", "failed")}
    tests_summary = {
        "passed": exit_code == 0 and total["failed"] == 0 and total["passed"] > 0,
        "exit_status": exit_code,
        "suites": suites,
        "total": total,
    }
    return tests_summary, scenarios


def write_risk_reports(out_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    import logging

    from cross_broker_risk.services.observability import LOGGER_NAME

    logging.getLogger(LOGGER_NAME).setLevel(logging.ERROR)
    settings = load_settings({})
    engine, provider = build_engine(settings)
    written = []
    assumptions: dict[str, Any] = {}
    for scenario in provider.list_scenarios():
        report = engine.run(provider.load(scenario))
        path = write_report(report, out_dir)
        written.append(
            {
                "file": path.name,
                "scenario_id": scenario,
                "report_id": report["report_id"],
                "completeness": report["completeness"]["status"],
                "warnings": len(report["warnings"]),
                "limit_breaches": len(report["limits"]["breaches"]),
            }
        )
        assumptions = {
            "schema_version": "cbpr.assumptions.v1",
            "engine_version": __version__,
            "mode": report["mode"],
            "assumptions": report["assumptions"],
            "risk_config": json.loads(settings.config_path.read_text("utf-8")),
            "stress_library": json.loads(settings.stress_library_path.read_text("utf-8")),
            "reused_code": {
                "package": "stress-testing-platform",
                "used_for": "Black-Scholes-Merton option value and delta",
                "pinned": _pinned_requirement("stress-testing-platform"),
                "license_declared": "MIT (pyproject.toml; no LICENSE file in the repository)",
            },
            "not_implemented": NOT_IMPLEMENTED,
            "not_verified": NOT_VERIFIED,
        }
    return written, assumptions


def _pinned_requirement(name: str) -> str:
    for line in (PROJECT_ROOT / "requirements.lock").read_text("utf-8").splitlines():
        if line.startswith(name):
            return line.strip()
    return "not pinned"


def render_markdown(report: dict[str, Any]) -> str:
    def mark(passed: bool) -> str:
        return "pass" if passed else "FAIL"

    lines = [
        "# Validation report",
        "",
        f"- Engine version: {report['engine_version']}",
        f"- Generated: {report['generated_at']}",
        f"- Mode: {report['mode']} (synthetic fixtures, offline)",
        f"- Overall: **{mark(report['passed'])}**",
        "",
        "This file records what one run of `make report` observed. It is not a claim about "
        "live brokers, real market data or production readiness.",
        "",
        "## Environment",
        "",
    ]
    lines += [f"- {key}: {value}" for key, value in report["environment"].items()]
    lines += ["", "## Checks", "", "| Check | Scope | Result | Summary |", "|---|---|---|---|"]
    for check in report["checks"]:
        lines.append(
            f"| {check['check']} | {check['scope']} | {mark(check['passed'])} | "
            f"{check['summary']} |"
        )
    lines += ["", "## Tests", "", "| Suite | Passed | Failed | Skipped |", "|---|---|---|---|"]
    for suite, counts in report["tests"]["suites"].items():
        lines.append(f"| {suite} | {counts['passed']} | {counts['failed']} | {counts['skipped']} |")
    lines += ["", "## Required scenarios", ""]
    for number, scenario in report["required_scenarios"].items():
        lines.append(
            f"{number}. {scenario['scenario']}: **{mark(scenario['passed'])}** "
            f"({len(scenario['assertions'])} tests)"
        )
        lines += [f"   - `{name}`: {outcome}" for name, outcome in scenario["assertions"].items()]
    lines += [
        "",
        "## Risk reports written",
        "",
        "| File | Report id | Completeness | Warnings | Limit breaches |",
        "|---|---|---|---|---|",
    ]
    for item in report["risk_reports"]:
        lines.append(
            f"| {item['file']} | {item['report_id']} | {item['completeness']} | "
            f"{item['warnings']} | {item['limit_breaches']} |"
        )
    lines += [
        "",
        "## Timing observations",
        "",
        f"{report['benchmark']['unit']}; {report['benchmark']['repeats']} timed runs after one "
        f"warm-up; seed {report['benchmark']['seed']}.",
        "",
        "| Workload | Measured | Input lines | Positions | Options | Median ms | Min ms | Max ms |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in report["benchmark"]["results"]:
        lines.append(
            f"| {row['workload']} | {row['measured']} | {row['input_lines']} | {row['positions']} "
            f"| {row['options']} | {row['median_ms']} | {row['min_ms']} | {row['max_ms']} |"
        )
    lines += [""] + [f"- {note}" for note in report["benchmark"]["notes"]]
    lines += ["", "## Not implemented", ""] + [f"- {item}" for item in report["not_implemented"]]
    lines += ["", "## Not verified", ""] + [f"- {item}" for item in report["not_verified"]]
    return "\n".join(lines) + "\n"


def assert_redacted(text: str, label: str) -> None:
    # The home directory covers the local user name wherever it appears in a
    # path. The bare user name is not checked: it can legitimately equal a
    # public repository owner in the pinned dependency URL.
    forbidden = {str(PROJECT_ROOT), str(Path.home()), platform.node()}
    leaked = [item for item in forbidden if item and len(item) > 2 and item in text]
    if leaked:
        raise SystemExit(f"{label}: contains a host name or absolute path; not written")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="reports")
    args = parser.parse_args()
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = PROJECT_ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    risk_reports, assumptions = write_risk_reports(out_dir)
    checks = [
        tool_check("lint", ["ruff", "check", *CODE_PATHS], "ruff check src tests scripts"),
        tool_check("format", ["ruff", "format", "--check", *CODE_PATHS], "ruff format --check"),
        tool_check("types", ["mypy", "src", "scripts"], "mypy (strict defs) on src and scripts"),
        tool_check(
            "static security",
            ["bandit", "-q", "-c", "pyproject.toml", "-r", "src", "scripts"],
            "bandit on src and scripts (B101 skipped, see pyproject.toml)",
        ),
        tool_check("dependency consistency", ["pip", "check"], "pip check on the environment"),
        lock_check(),
        secrets_check(),
        fixtures_check(),
    ]
    tests, scenarios = run_tests()
    bench = benchmark.run_benchmark()

    passed = (
        all(check["passed"] for check in checks)
        and tests["passed"]
        and all(scenario["passed"] for scenario in scenarios.values())
    )
    report = {
        "schema_version": "cbpr.validation_report.v1",
        "engine_version": __version__,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "fixture",
        "passed": passed,
        "environment": bench["environment"],
        "checks": checks,
        "tests": tests,
        "required_scenarios": scenarios,
        "risk_reports": risk_reports,
        "benchmark": {key: bench[key] for key in ("unit", "repeats", "seed", "results", "notes")},
        "not_implemented": NOT_IMPLEMENTED,
        "not_verified": NOT_VERIFIED,
    }

    outputs = {
        "assumptions.json": json.dumps(assumptions, indent=2, ensure_ascii=False) + "\n",
        "benchmark.json": json.dumps(bench, indent=2) + "\n",
        "validation_report.json": json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        "validation_report.md": render_markdown(report),
    }
    for name, text in outputs.items():
        assert_redacted(text, name)
        (out_dir / name).write_text(text, encoding="utf-8")

    for check in checks:
        print(f"{'ok  ' if check['passed'] else 'FAIL'} {check['check']}: {check['summary']}")
    for suite, counts in tests["suites"].items():
        print(f"{'ok  ' if not counts['failed'] else 'FAIL'} tests/{suite}: {counts}")
    for number, scenario in scenarios.items():
        print(
            f"{'ok  ' if scenario['passed'] else 'FAIL'} scenario {number}: {scenario['scenario']}"
        )
    for item in risk_reports:
        print(f"wrote {item['file']} ({item['completeness']})")
    for name in outputs:
        print(f"wrote {name}")
    print(f"validation: {'PASS' if passed else 'FAIL'} -> {out_dir.relative_to(PROJECT_ROOT)}/")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
