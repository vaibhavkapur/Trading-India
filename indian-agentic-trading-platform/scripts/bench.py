#!/usr/bin/env python3
"""Measured local workload against the running fixture stack. Writes reports/bench.json.

These are measurements of a synthetic, single-machine fixture stack. They say nothing about any real broker, exchange or
production deployment. The benchmark needs a fresh scenario stream: run `make down && make reset-fixture && make up` first.

What is measured (and compared with the plan's proposed local targets):
  reads          GET /status and GET /quotes latency
  pump           market events applied to the read model per second (aggregator adapter -> PostgreSQL), warm
  preview        deterministic proposal validation latency, warm, no LLM (there is none)
  concurrency    N approved orders submitted at once against one account whose cash covers only some of them
"""
from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import pathlib
import platform
import statistics
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "e2e"))
from client import Client  # noqa: E402

NSE = "fixture:NSE:CASH:EQ:FIXCO"
ZERODHA = "acct_zerodha_main"


def pct(values: list, p: float) -> float:
    s = sorted(values)
    if not s:
        return float("nan")
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def stats(ms: list, errors: int = 0) -> dict:
    return {"samples": len(ms), "errors": errors, "p50_ms": round(pct(ms, 0.50), 1), "p95_ms": round(pct(ms, 0.95), 1), "p99_ms": round(pct(ms, 0.99), 1),
            "max_ms": round(max(ms), 1) if ms else None, "mean_ms": round(statistics.fmean(ms), 1) if ms else None}


def timed(fn):
    """One paced call. The BFF rate-limits each session (20 requests/s, burst 40); the benchmark stays under it so it
    measures the service, not the limiter. A 429 is retried after a pause and never counted as a sample."""
    while True:
        time.sleep(0.06)
        t = time.perf_counter()
        status, body = fn()
        ms = (time.perf_counter() - t) * 1000
        if status != 429:
            return ms, status, body
        time.sleep(1.0)


def cmd(args: list) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=10).stdout.strip().splitlines()[0]
    except Exception:
        return "unavailable"


def main() -> int:
    c = Client()
    if c.login()[0] != 200:
        sys.exit("cannot sign in: is the stack up? (make up)")
    st = c.get("/status")[1]
    if st["market_cursor"] > 400:
        sys.exit("the scenario stream is already partly consumed (cursor %d). Run: make down && make reset-fixture && make up" % st["market_cursor"])
    report = {"measured_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": st["mode"],
              "scenario_hash": st["scenario_hash"], "data": "synthetic fixture", "llm_calls": 0,
              "environment": {"platform": platform.platform(), "machine": platform.machine(), "cpu_count": os.cpu_count(), "python": platform.python_version(),
                              "go": cmd(["go", "version"]), "postgres": "postgres:16-alpine (docker, local volume)",
                              "topology": "all processes on one host, loopback; adapters are subprocess calls into sibling components"},
              "caveats": ["Single run, no repetition across cold starts.", "The coordinator keeps long-lived adapter workers (ADR-011); the first call to each component after start-up pays an interpreter start and is excluded by the warm-up only for the components the warm-up touches.",
                          "The scenario stream holds 2,062 events, so pump throughput is measured over three 300-event batches with no working order, not sustained for 60 s. With a working order every quote is offered to the paper matcher one at a time and throughput is far lower.",
                          "No real broker performance is measured or implied."]}

    # ---- warm-up, then reads
    timed(lambda: c.post("/fixture/advance", {"events": 100}))
    for _ in range(5):
        timed(lambda: c.get("/status"))
        timed(lambda: c.get("/quotes?listing_id=" + NSE))
    report["reads"] = {"status": stats([timed(lambda: c.get("/status"))[0] for _ in range(60)]),
                       "quotes_one_listing": stats([timed(lambda: c.get("/quotes?listing_id=" + NSE))[0] for _ in range(60)])}

    # ---- pump throughput (three batches)
    batches = []
    for _ in range(3):
        ms, status, body = timed(lambda: c.post("/fixture/advance", {"events": 300}))
        if status == 200 and body["applied"]:
            batches.append({"events": body["applied"], "wall_ms": round(ms, 1), "events_per_second": round(body["applied"] / (ms / 1000), 1)})
    report["pump"] = {"batches": batches, "target": "p95 quote-to-read-model <= 250 ms at 1,000 events/s (proposed, plan section 11)",
                      "per_event_ms": round(statistics.fmean(b["wall_ms"] / b["events"] for b in batches), 2) if batches else None,
                      "throughput_target_met_over_batches": bool(batches) and min(b["events_per_second"] for b in batches) >= 1000}

    # ---- preview latency (warm; each preview is preceded by a few events so the quote is fresh)
    previews, errors, proposals = [], 0, []
    for i in range(20):
        timed(lambda: c.post("/fixture/advance", {"events": 12}))
        snap = timed(lambda: c.get("/quotes?listing_id=" + NSE))[2]["snapshots"][0]
        q = [x for x in snap["quotes"] if x["source"]["broker"] == "zerodha"][0]
        if q["ask_paise"] is None:
            continue
        ms, status, body = timed(lambda: c.post("/proposals", {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": 20 + i, "order_type": "LIMIT",
                                                                "product": "DELIVERY", "tif": "DAY", "limit_paise": q["ask_paise"]}))
        if status == 201:
            previews.append(ms)
            proposals.append(body)
        else:
            errors += 1
            report.setdefault("preview_errors", []).append((body.get("error") or {}).get("detail", {}).get("reasons", [str(status)])[:2])
    calls = timed(lambda: c.get("/status"))[2].get("adapter_calls", {})
    report["preview"] = {**stats(previews, errors), "target": "p95 <= 200 ms with warm local dependencies, LLM excluded (proposed)",
                         "adapter_calls_per_preview": 9,
                         "adapter_mean_ms": {k: round(v["total_ms"] / v["calls"], 1) for k, v in sorted(calls.items()) if v["calls"] and k.split(".")[1] in (
                             "resolve", "estimate", "route", "assess", "evaluate", "gate_propose", "preview")}}

    # ---- concurrency: approve the last 8 proposals and submit them all at once. Larger orders would be refused by the
    # consolidated concentration limit, so cash is not the binding constraint here; the open-order limit (5) and the
    # per-second rate gate (5) are, and both are evaluated inside the same locked transaction as the reservation.
    batch = proposals[-8:]
    approvals = []
    for pr in batch:
        _, status, ap = timed(lambda: c.post("/proposals/%s/approve" % pr["proposal_id"], {"terms_hash": pr["terms_hash"]}, c.key("bench")))
        if status == 200:
            approvals.append((pr, ap))
    before = timed(lambda: c.get("/portfolios/" + ZERODHA))[2]["paper"]["cash"]

    def submit(pair):
        pr, ap = pair
        cl = Client()
        cl.jar, cl.opener, cl.csrf = c.jar, c.opener, c.csrf  # same session, separate request objects
        t = time.perf_counter()
        status, body = cl.post("/orders", {"proposal_id": pr["proposal_id"], "approval_id": ap["approval_id"]}, cl.key("bench"))
        return (time.perf_counter() - t) * 1000, status, (body.get("error") or {}).get("code")

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(approvals) or 1) as pool:
        results = list(pool.map(submit, approvals))
    accepted = [r for r in results if r[1] == 202]
    time.sleep(2)
    after = timed(lambda: c.get("/portfolios/" + ZERODHA))[2]["paper"]["cash"]
    reserved = sum(pr["proposal"]["notional_paise"] + pr["proposal"]["terms"]["fee_ceiling_paise"] for (pr, _), r in zip(approvals, results) if r[1] == 202)
    report["concurrency"] = {
        "attempts": len(results), "accepted": len(accepted), "denied": {code: sum(1 for r in results if r[2] == code) for code in {r[2] for r in results if r[2]}},
        "cash_before_paise": before["available_paise"], "reserved_by_accepted_paise": reserved, "cash_available_after_paise": after["available_paise"],
        "overspend": reserved > before["available_paise"] or after["available_paise"] < 0, "submit_latency": stats([r[0] for r in results]),
        "target": "100 concurrent submit attempts against a constrained virtual account with zero overspend (proposed)",
        "max_accepted_allowed_by_policy": 5,
        "note": "8 simultaneous submits on one account. The scenario allows 5 open orders and 5 orders per second, so at most 5 may be accepted. "
                "The cash-constrained 100-way race is exercised in internal/coordinator TestE12_ParallelSubmissionsCannotOverspend."}
    ledger = timed(lambda: c.get("/status"))[2]["ledger"]
    report["ledger_imbalance_paise"] = ledger["imbalance_paise"]
    p, pump, conc = report["preview"], report["pump"], report["concurrency"]
    report["summary_lines"] = [
        "Preview (deterministic, 9 component calls, no LLM): p50 %s ms, p95 %s ms over %d samples (proposed target p95 <= 200 ms: %s)." % (
            p["p50_ms"], p["p95_ms"], p["samples"], "met" if p["samples"] and p["p95_ms"] <= 200 else "NOT met"),
        "Market pump: %s ms per event applied to the read model (%s events/s over 300-event batches, no working order; proposed target 1,000 events/s: %s; not sustained for 60 s, the stream is too short)." % (
            pump["per_event_ms"], ", ".join(str(b["events_per_second"]) for b in pump["batches"]), "met" if pump["throughput_target_met_over_batches"] else "NOT met"),
        "Reads: GET /status p95 %s ms; GET /quotes p95 %s ms." % (report["reads"]["status"]["p95_ms"], report["reads"]["quotes_one_listing"]["p95_ms"]),
        "Concurrent submit: %d attempts at once, %d accepted (policy allows at most 5), denied %s, overspend: %s; ledger imbalance %d paise." % (
            conc["attempts"], conc["accepted"], json.dumps(conc["denied"]), conc["overspend"], report["ledger_imbalance_paise"]),
        "Environment: %s, %s CPUs, single host, loopback. Synthetic fixture; no real broker performance is implied." % (platform.platform(), os.cpu_count()),
    ]
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "bench.json").write_text(json.dumps(report, indent=1) + "\n")
    print("\n".join(report["summary_lines"]))
    return 1 if conc["overspend"] or conc["accepted"] > 5 or not p["samples"] or report["ledger_imbalance_paise"] != 0 else 0


if __name__ == "__main__":
    sys.exit(main())
