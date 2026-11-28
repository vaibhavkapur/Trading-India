"""Measure latency on a documented workload and write the numbers down.

    python -m atp_india.perf [--output reports/perf-report.json] [--lifecycles 48] [--reads 300]

What is measured
    * Go micro-benchmarks of the policy evaluation and the terms hash
      (``go test -bench``), if a Go toolchain is on PATH.
    * End-to-end operations against a real policy-gate process on a loopback
      port, driven by one sequential client in this Python process:
      a clarification, a full proposal, an approval, an execution, an audit
      reconstruction, and two read endpoints.
    * The same quote read from eight concurrent threads.

What it is not
    A capacity test. The gate here is one process with a frozen fixture clock,
    a simulated venue in the same process and a local disk. The numbers show
    what the control path costs on this machine and nothing about a broker,
    an exchange or a network. No threshold is asserted: the report records
    measurements, and fails only if an operation did not behave as expected.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from atp_india.harness.gate_process import DEFAULT_BINARY
from atp_india.harness.world import World

ROOT = Path(__file__).resolve().parents[2]
BATCH = 16  # lifecycles between fixture resets; see workload notes
# p95 targets in milliseconds, set at roughly three times what the baseline
# machine showed on 28 November 2026 (see docs/assumptions.md). They are local
# regression guides for this fixture workload, not service levels. A miss is
# reported, not failed: a slower machine must not turn the build red.
TARGETS_P95_MS: dict[str, float] = {
    "agent.clarification": 60.0,
    "agent.proposal": 200.0,
    "owner.approval": 90.0,
    "owner.execution": 180.0,
    "owner.audit_reconstruct": 35.0,
    "read.quote": 1.0,
    "read.instrument_search": 1.0,
}
BENCH_LINE = re.compile(
    r"^(Benchmark\w+?)(?:-\d+)?\s+(\d+)\s+([\d.]+) ns/op(?:\s+(\d+) B/op\s+(\d+) allocs/op)?"
)


def percentile(sorted_values: list[float], fraction: float) -> float:
    """Nearest-rank percentile: the smallest value with at least ``fraction`` of samples at or below it."""
    rank = max(1, math.ceil(fraction * len(sorted_values)))
    return sorted_values[rank - 1]


def summarise(samples_ms: list[float]) -> dict[str, Any]:
    values = sorted(samples_ms)
    return {
        "samples": len(values),
        "min_ms": round(values[0], 3),
        "p50_ms": round(percentile(values, 0.50), 3),
        "p95_ms": round(percentile(values, 0.95), 3),
        "p99_ms": round(percentile(values, 0.99), 3),
        "max_ms": round(values[-1], 3),
        "mean_ms": round(sum(values) / len(values), 3),
    }


def timed[T](samples: list[float], call: Callable[[], T]) -> T:
    start = time.perf_counter()
    result = call()
    samples.append((time.perf_counter() - start) * 1000)
    return result


class Unexpected(RuntimeError):
    """An operation in the workload did not do what the workload assumes."""


def expect(condition: bool, what: str) -> None:
    if not condition:
        raise Unexpected(what)


def run_end_to_end(lifecycles: int, reads: int) -> dict[str, Any]:
    samples: dict[str, list[float]] = {
        "agent.clarification": [],
        "agent.proposal": [],
        "owner.approval": [],
        "owner.execution": [],
        "owner.audit_reconstruct": [],
        "read.quote": [],
        "read.instrument_search": [],
    }
    with World() as w:
        for _ in range(5):  # warm-up: connections, imports, page cache
            w.broker.get_quote("NSE:MERUBANK")
            w.ask("Buy 10 shares of MERUBANK")
        w.admin.reset()

        for _ in range(reads):
            quote = timed(samples["read.quote"], lambda: w.broker.get_quote("NSE:MERUBANK"))
            expect(quote.data["ask_paise"] == 245050, "quote read returned the fixture quote")
            found = timed(
                samples["read.instrument_search"], lambda: w.broker.search_instruments("MERUBANK", None)
            )
            expect(len(found.data) == 3, "instrument search returned three candidates")

        for _ in range(reads // 3):
            out = timed(samples["agent.clarification"], lambda: w.ask("Buy 10 shares of MERUBANK"))
            expect(out.status == "NEEDS_CLARIFICATION", "ambiguous request was asked about")

        audit_events = 0
        for i in range(lifecycles):
            if i and i % BATCH == 0:
                audit_events += int(w.owner.audit_verify()["events"])
                w.admin.reset()
            text = ("Buy" if i % 2 == 0 else "Sell") + " 10 NSE:MERUBANK CNC"
            out = timed(samples["agent.proposal"], partial(w.ask, text))
            expect(
                out.status == "PROPOSED" and out.proposal is not None,
                f"{text!r} was proposed (got {out.status})",
            )
            view = out.proposal
            if view is None:
                raise Unexpected("no proposal")
            grant = timed(samples["owner.approval"], partial(w.owner.approve, view))
            token = grant.approval_token or ""
            done = timed(
                samples["owner.execution"],
                partial(w.owner.execute, view.proposal_id, token, view.terms_hash),
            )
            expect((done.outcome, done.filled_quantity) == ("ACKED", 10), "the paper order filled")
            r = timed(samples["owner.audit_reconstruct"], partial(w.owner.reconstruct, view.proposal_id))
            expect(r["complete"] is True, "the audit reconstruction was complete")
            w.admin.advance(61)  # untimed: clears the duplicate window and the order-rate limits
        verified = w.owner.audit_verify()
        audit_events += int(verified["events"])
        expect(verified["ok"] is True, "the audit chain verified at the end")

        threads, per_thread = 8, max(1, reads // 8)
        latencies: list[float] = []

        def reader(_: int) -> list[float]:
            mine: list[float] = []
            for _ in range(per_thread):
                timed(mine, lambda: w.broker.get_quote("NSE:MERUBANK"))
            return mine

        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=threads) as pool:
            for chunk in pool.map(reader, range(threads)):
                latencies.extend(chunk)
        elapsed = time.perf_counter() - start

    return {
        "operations": {name: summarise(values) for name, values in samples.items() if values},
        "concurrent_quote_reads": {
            "threads": threads,
            "requests": len(latencies),
            "elapsed_s": round(elapsed, 3),
            "requests_per_second": round(len(latencies) / elapsed, 1),
            **summarise(latencies),
        },
        "audit_events_written": audit_events,
    }


def run_go_benchmarks(benchtime: str) -> dict[str, Any]:
    go = shutil.which("go")
    if go is None:
        return {"status": "skipped", "reason": "no Go toolchain on PATH"}
    command = [
        go,
        "test",
        "-run",
        "^$",
        "-bench",
        ".",
        "-benchmem",
        "-benchtime",
        benchtime,
        "-count",
        "1",
        "./internal/policy/",
    ]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv; the Go toolchain found on PATH
            command, cwd=ROOT / "gate", capture_output=True, text=True, timeout=300, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "reason": type(exc).__name__, "command": " ".join(command[1:])}
    results = {}
    for line in proc.stdout.splitlines():
        match = BENCH_LINE.match(line)
        if match:
            name, iterations, ns, bytes_per_op, allocs = match.groups()
            results[name] = {
                "iterations": int(iterations),
                "ns_per_op": float(ns),
                "bytes_per_op": int(bytes_per_op) if bytes_per_op else None,
                "allocs_per_op": int(allocs) if allocs else None,
            }
    status = "ok" if proc.returncode == 0 and results else "error"
    out: dict[str, Any] = {"status": status, "command": "go " + " ".join(command[1:]), "benchmarks": results}
    if status != "ok":
        out["reason"] = (proc.stderr or proc.stdout).strip()[-400:]
    return out


def environment() -> dict[str, Any]:
    go_version = None
    go = shutil.which("go")
    if go:
        try:
            go_version = subprocess.run(  # noqa: S603 - fixed argv
                [go, "version"], capture_output=True, text=True, timeout=30, check=False
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            go_version = None
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "go": go_version,
        "gate": "one bin/policy-gate process, fixture mode, frozen fixture clock, loopback HTTP, state on local disk",
        "client": "this Python process; httpx with keep-alive; one sequential client unless stated",
    }


WORKLOAD = {
    "read.quote": "GET /sandbox/v1/quotes/NSE:MERUBANK with the agent credential, parsed into the strict contract",
    "read.instrument_search": "GET /sandbox/v1/instruments?query=MERUBANK (three candidates)",
    "agent.clarification": "Agent.handle('Buy 10 shares of MERUBANK'): planner, one instrument search, three audit events, "
    "no proposal",
    "agent.proposal": "Agent.handle('Buy|Sell 10 NSE:MERUBANK CNC'): planner, instrument search, quote, funds, holdings, "
    "audit events, evidence and terms hashing, POST /v1/proposals with the gate's 34-check policy evaluation",
    "owner.approval": "POST /v1/approvals by terms hash (policy state check, token minting, audit append)",
    "owner.execution": "POST /v1/executions (token verification, second full policy evaluation, one-use consumption, "
    "simulated venue fill, audit appends)",
    "owner.audit_reconstruct": "GET /v1/audit/reconstruct (chain verification plus replay of each recorded decision)",
    "between_lifecycles": "untimed: the fixture clock is advanced 61 s to clear the duplicate-proposal window and the "
    f"order-rate limits; the fixture is reset every {BATCH} lifecycles to stay under the daily notional limit, which "
    "also empties the audit log, so the log never holds more than about 300 events",
    "sides": "buys and sells alternate so the position limit is not reached",
}


def format_table(report: dict[str, Any]) -> str:
    lines = [f"{'operation':<26} {'n':>5} {'p50 ms':>9} {'p95 ms':>9} {'p99 ms':>9} {'max ms':>9}"]
    for name, s in report["end_to_end"]["operations"].items():
        lines.append(
            f"{name:<26} {s['samples']:>5} {s['p50_ms']:>9.2f} {s['p95_ms']:>9.2f} {s['p99_ms']:>9.2f} {s['max_ms']:>9.2f}"
        )
    missed = [name for name, t in report["targets"]["operations"].items() if not t["met"]]
    lines.append(
        f"\np95 targets ({report['targets']['basis']}): "
        + (f"missed for {', '.join(missed)}" if missed else "all met")
    )
    c = report["end_to_end"]["concurrent_quote_reads"]
    lines.append(
        f"\nconcurrent quote reads: {c['threads']} threads, {c['requests']} requests, "
        f"{c['requests_per_second']} req/s, p95 {c['p95_ms']:.2f} ms"
    )
    go = report["go_benchmarks"]
    if go["status"] == "ok":
        lines.append("")
        for name, b in go["benchmarks"].items():
            lines.append(f"{name:<26} {b['ns_per_op'] / 1000:>9.2f} µs/op  {b['allocs_per_op']} allocs/op")
    else:
        lines.append(f"\nGo benchmarks {go['status']}: {go.get('reason', '')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--output", type=Path, help="write the JSON report here")
    parser.add_argument(
        "--lifecycles", type=int, default=48, help="propose/approve/execute/reconstruct rounds"
    )
    parser.add_argument("--reads", type=int, default=300, help="sequential reads of each read endpoint")
    parser.add_argument("--benchtime", default="1s", help="passed to go test -benchtime")
    args = parser.parse_args(argv)
    if args.lifecycles < 1 or args.reads < 8:
        parser.error("--lifecycles must be at least 1 and --reads at least 8")
    if not DEFAULT_BINARY.is_file():
        print(f"{DEFAULT_BINARY} is missing; run `make build` first", file=sys.stderr)
        return 2

    try:
        end_to_end = run_end_to_end(args.lifecycles, args.reads)
    except Unexpected as exc:
        print(f"workload did not behave as expected: {exc}", file=sys.stderr)
        return 1
    report = {
        "schema_version": "1.0",
        "report": "atp-india-performance",
        "measured_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "environment": environment(),
        "parameters": {"lifecycles": args.lifecycles, "reads": args.reads, "benchtime": args.benchtime},
        "workload": WORKLOAD,
        "method": "wall-clock time.perf_counter around each call in the client; nearest-rank percentiles; "
        "five warm-up rounds discarded; targets are reported, not asserted",
        "limits": "single machine, loopback, simulated venue, synthetic data: not a capacity or broker-latency figure",
        "seed": "none: the workload has no random inputs; fixtures and the frozen fixture clock fix every value "
        "except the approval nonce, which does not affect timing",
        "end_to_end": end_to_end,
        "targets": {
            "basis": "about 3x the baseline machine's p95; informational, not asserted",
            "operations": {
                name: {
                    "p95_target_ms": target,
                    "p95_observed_ms": end_to_end["operations"][name]["p95_ms"],
                    "met": end_to_end["operations"][name]["p95_ms"] <= target,
                }
                for name, target in TARGETS_P95_MS.items()
            },
        },
        "go_benchmarks": run_go_benchmarks(args.benchtime),
    }
    print(format_table(report))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(f"\nreport written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
