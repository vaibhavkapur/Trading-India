"""Run the evaluation suite and write a machine-readable report.

    python -m atp_india.evals --output reports/eval-report.json [--only PREFIX]

Exit status is 0 only when every case passes.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from atp_india.evals import CASES, REQUIREMENTS, run_case
from atp_india.harness.gate_process import DEFAULT_BINARY


def build_report(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_requirement: dict[str, dict[str, Any]] = {}
    for key, title in REQUIREMENTS.items():
        relevant = [r for r in results if key in r["requirements"]]
        by_requirement[key] = {
            "title": title,
            "cases": len(relevant),
            "passed": sum(r["passed"] for r in relevant),
            "checks": sum(len(r["checks"]) for r in relevant),
            "satisfied": bool(relevant) and all(r["passed"] for r in relevant),
        }
    return {
        "schema_version": "1.0",
        "suite": "atp-india-evals",
        "environment": "fixture mode; synthetic data; real policy-gate process on loopback; frozen fixture clock",
        "summary": {
            "cases": len(results),
            "passed": sum(r["passed"] for r in results),
            "failed": sum(not r["passed"] for r in results),
            "checks": sum(len(r["checks"]) for r in results),
        },
        "requirements": by_requirement,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--output", type=Path, help="write the JSON report here")
    parser.add_argument("--only", default="", help="run only cases whose id starts with this prefix")
    args = parser.parse_args(argv)

    if not DEFAULT_BINARY.is_file():
        print(f"{DEFAULT_BINARY} is missing; run `make build` first", file=sys.stderr)
        return 2
    selected = [c for c in CASES if c.id.startswith(args.only)]
    if not selected:
        print(f"no case id starts with {args.only!r}", file=sys.stderr)
        return 2

    results = []
    for c in selected:
        result = run_case(c)
        results.append(result)
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"{mark}  {c.id:<46} {len(result['checks']):>3} checks  {result['duration_ms']:>7.1f} ms")
        if not result["passed"]:
            print(f"      {result['error']}")

    report = build_report(results)
    print()
    for key, entry in report["requirements"].items():
        if entry["cases"]:
            state = "satisfied" if entry["satisfied"] else "NOT SATISFIED"
            print(f"{key:<13} {entry['title']:<48} {entry['passed']}/{entry['cases']} cases  {state}")
    summary = report["summary"]
    print(f"\n{summary['passed']}/{summary['cases']} cases passed, {summary['checks']} checks")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(f"report written to {args.output}")
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
