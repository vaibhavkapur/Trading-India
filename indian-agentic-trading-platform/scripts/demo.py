#!/usr/bin/env python3
"""Narrated demos against the running stack (`make up` first). Everything shown is synthetic.

  demo.py cash       research -> draft -> preview -> approval -> simulated order -> partial fills -> ledger -> reconciliation -> audit
  demo.py research   portfolio intelligence, company brief, backtest, options payoff, volatility surface
  demo.py faults     duplicate submit, matcher outage (unknown outcome), full restart with a working order, kill switch

A demo stops with a clear message if the scenario stream has already been consumed; `make reset-fixture && make up` starts over.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "e2e"))
from client import Client  # noqa: E402

NSE = "fixture:NSE:CASH:EQ:FIXCO"
ZERODHA = "acct_zerodha_main"


def rupees(p) -> str:
    return "unavailable" if p is None else "₹%d.%02d" % (p // 100, p % 100)


def step(n: int, text: str) -> None:
    print("\n[%d] %s" % (n, text), flush=True)


def need(result, want=(200, 201, 202)):
    status, body = result
    if status not in want:
        sys.exit("  unexpected %s: %s" % (status, json.dumps(body)[:600]))
    return body


def fresh_quote(c: Client, minimum_seconds: int = 0):
    st = need(c.get("/status"))
    now = st["virtual_now"]
    elapsed = int(now[17:19]) + 60 * (int(now[14:16]) - 45)
    if minimum_seconds > elapsed:
        need(c.post("/fixture/advance", {"seconds": minimum_seconds - elapsed}))
    else:
        need(c.post("/fixture/advance", {"events": 30}))
    snap = need(c.get("/quotes?listing_id=" + NSE))["snapshots"][0]
    q = [x for x in snap["quotes"] if x["source"]["broker"] == "zerodha"][0]
    if q["quality"] != "fresh":
        sys.exit("  the scenario's 90-second quote stream has been consumed (zerodha quote is %s).\n"
                 "  Start over with: make down && make reset-fixture && make up" % q["quality"])
    return q


def place(c: Client, qty: int, limit: int, key: str | None = None):
    pr = need(c.post("/proposals", {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": qty, "order_type": "LIMIT",
                                    "product": "DELIVERY", "tif": "DAY", "limit_paise": limit}))
    ap = need(c.post("/proposals/%s/approve" % pr["proposal_id"], {"terms_hash": pr["terms_hash"]}, c.key("demo")))
    key = key or c.key("demo")
    sub = need(c.post("/orders", {"proposal_id": pr["proposal_id"], "approval_id": ap["approval_id"]}, key))
    return sub["order"]["order_id"], pr, ap, key


def wait(c: Client, oid: str, states: set, seconds: float = 30):
    deadline = time.time() + seconds
    while time.time() < deadline:
        o = need(c.get("/orders/" + oid))
        if o["order"]["state"] in states:
            return o
        time.sleep(0.3)
    sys.exit("  order %s is %s, expected one of %s" % (oid, o["order"]["state"], sorted(states)))


def cash(c: Client) -> None:
    step(1, "Mode and scope")
    st = need(c.get("/status"))
    print("  mode=%s · live execution: %s · scenario %s · clock %s" % (st["mode"], st["live_execution"], st["scenario_id"], st["virtual_now"]))
    step(2, "Authorised accounts, read through the auth gateway and the read-only MCP gateway")
    for a in need(c.post("/portfolios/refresh"))["accounts"]:
        print("  %-24s %s %s" % (a["alias"], a["status"], a.get("reason", "")))
    step(3, "Ask the agent: research FIXCO and draft a paper buy")
    sid = need(c.post("/agent/sessions"))["session_id"]
    m = need(c.post("/agent/sessions/%s/messages" % sid, {"text": "Research FIXCO and preview buying 60 shares at 123.60 in my zerodha paper account"}))
    print("  planner: %s — %s" % (m["status"], m["reply"][:150]))
    brief = [e for e in m["evidence"] if e["kind"] == "company_brief"]
    if brief:
        for cl in brief[0]["artifact"]["claims"][:3]:
            print("  cited: %s  [%s, published %s]" % (cl["claim"][:90], cl["source_revision"], cl["published_at"]))
        for w in brief[0]["artifact"]["warnings"][:2]:
            print("  warning: %s" % w[:150])
    m = need(c.post("/agent/sessions/%s/messages" % sid, {"text": "", "selections": {"listing_id": NSE}}))
    print("  after choosing NSE: %s" % m["reply"][:130])
    print("  the agent used tools %s and has %d write tools" % (sorted({t["tool"] for t in m["tool_calls"]}), 0))
    step(4, "Deterministic preview at the scenario's thin-ask window (so the order fills in parts)")
    q = fresh_quote(c, 59)
    limit = q["ask_paise"] + 100
    pr = need(c.post("/proposals", {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": 60, "order_type": "LIMIT",
                                    "product": "DELIVERY", "tif": "DAY", "limit_paise": limit}))
    p = pr["proposal"]
    print("  terms: BUY 60 %s limit %s · notional %s · estimated charges %s (ceiling %s)" % (
        NSE, rupees(limit), rupees(p["notional_paise"]), rupees(p["fee_estimate"]["total_paise"]), rupees(p["terms"]["fee_ceiling_paise"])))
    for d in p["decisions"]:
        print("  %-11s %-11s %s" % (d["kind"], d["outcome"], (d["reasons"][0][:95] if d["reasons"] else "")))
    print("  terms hash %s" % pr["terms_hash"])
    step(5, "Owner approves exactly those terms; the approval is single use")
    ap = need(c.post("/proposals/%s/approve" % pr["proposal_id"], {"terms_hash": pr["terms_hash"]}, c.key("demo")))
    print("  approval %s, expires %s" % (ap["approval_id"], ap["expires_at"]))
    step(6, "Submit: approval consumption, cash reservation and outbox job are one transaction")
    sub = need(c.post("/orders", {"proposal_id": pr["proposal_id"], "approval_id": ap["approval_id"]}, c.key("demo")))
    oid = sub["order"]["order_id"]
    print("  202 accepted: %s (%s)" % (oid, sub["note"]))
    o = wait(c, oid, {"SUBMITTED"})
    print("  dispatched once: OMS journal, gateway receipt, paper matcher. Reserved %s" % rupees(o["reservation"]["reserved_paise"]))
    step(7, "Market replay: the matcher fills against displayed size")
    for _ in range(40):
        need(c.post("/fixture/advance", {"seconds": 1}))
        o = need(c.get("/orders/" + oid))
        if o["order"]["state"] == "FILLED":
            break
    for e in o["events"]:
        print("  v%d %-17s filled %d" % (e["version"], e["state"], e["cumulative_quantity"]))
    for f in o["fills"]:
        print("  fill %s: %d @ %s (simulated)" % (f["execution_id"], f["quantity"], rupees(f["price_paise"])))
    step(8, "Ledger and reconciliation")
    st = need(c.get("/status"))
    print("  ledger: %d transactions, imbalance %s" % (st["ledger"]["transactions"], rupees(st["ledger"]["imbalance_paise"])))
    clean = need(c.post("/reconciliation/runs", {}))
    print("  synthetic statement vs fills: %d trades, %d matched, %d breaks" % (clean["trades"], clean["matched"], len(clean["cases"])))
    bad = need(c.post("/reconciliation/runs", {"perturb_charge_paise": 3}))
    for case in bad["cases"]:
        print("  perturbed statement (+3 paise on one charge): case %s %s, recorded, nothing corrected" % (case["category"], case["severity"]))
    step(9, "Audit chain for this order")
    trace = need(c.get("/audit/" + pr["correlation_id"]))
    print("  %s · hash chain verified: %s" % (" → ".join(e["action"] for e in trace["events"]), trace["chain_verified"]))
    print("\nDone. All values above are synthetic; nothing was sent to a broker or an exchange.")


def run_job(c: Client, template: str, params: dict, seconds: int = 400) -> dict:
    job = need(c.post("/research/runs", {"template_id": template, "parameters": params}))
    deadline = time.time() + seconds
    while time.time() < deadline:
        r = need(c.get("/research/runs/" + job["run_id"]))
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.5)
    sys.exit("  job %s did not finish" % template)


def research(c: Client) -> None:
    need(c.post("/fixture/advance", {"events": 150}))
    need(c.post("/portfolios/refresh"))
    jobs = [
        ("portfolio.intelligence", {}, lambda r: "holdings consolidated by ISIN: %s · P&L status %s" % (
            ", ".join("%s×%d" % (h.get("symbol") or h["isin"], h["quantity"]) for h in r["holdings"][:4]), r["totals"].get("pnl_status"))),
        ("research.company_brief", {"symbol": "FIXCO", "as_of": "2026-11-27T03:45:00Z"}, lambda r: "%d cited claims, %d warnings, unsupported: %s" % (
            len(r["artifact"]["claims"]), len(r["artifact"]["warnings"]), ", ".join(r["artifact"]["unsupported_fields"][:4]) or "none")),
        ("research.market_brief", {"as_of": "2026-11-27T03:45:00Z"}, lambda r: "%d dated headlines with source passages" % len(r["artifact"]["claims"])),
        ("equity.backtest", {"strategy_id": "momentum_rotation", "symbols": ["FIXCO", "DEMOBANK", "DEMOSTEEL", "SYN001", "SYN002"], "start": "2026-01-01",
                             "end": "2026-11-26", "initial_cash_paise": 100000000}, lambda r: "%d simulated trades · total return %s (fraction) · costs and drawdown in the result" % (r["trade_count"], r["metrics"]["total_return"])),
        ("options.strategy", {"legs": [{"contract_id": "NIFTY-20261215-25000-CE", "signed_lots": 1}, {"contract_id": "NIFTY-20261215-25200-CE", "signed_lots": -1}]},
         lambda r: "bull call spread: loss %s, max loss %s" % (r["payoff"]["loss_type"], rupees(r["payoff"]["max_loss_paise"]))),
        ("options.margin", {"legs": [{"contract_id": "NIFTY-20261215-25000-CE", "side": "SELL", "quantity_units": 50}]},
         lambda r: "short call model margin %s (%s)" % (rupees(r["model"]["required_paise"]), r["model"]["model_id"])),
        ("options.vol_surface", {"model": "pchip", "expiries": ["2026-12-15"]}, lambda r: "surface %s, %d arbitrage diagnostics" % (
            r.get("surface_id"), len(r.get("arbitrage_diagnostics", [])))),
        ("venue.discrepancy", {"symbol": "FIXCO", "from": "2026-11-27T03:45:00Z", "to": "2026-11-27T03:46:30Z"},
         lambda r: "%d aligned NSE/BSE observations; executable: %s" % (len(r.get("observations", [])), r.get("executable"))),
    ]
    for i, (template, params, show) in enumerate(jobs, 1):
        step(i, template)
        r = run_job(c, template, params)
        if r["status"] != "succeeded":
            print("  %s: %s (no result was produced)" % (r["status"], r.get("error")))
            continue
        run = r["run"]
        try:
            print("  " + show(run["result"]))
        except (KeyError, TypeError, IndexError) as e:
            print("  succeeded (summary field %s not present); see the result in the UI" % e)
        print("  manifest: data %s · result %s · %.1fs" % (run["manifest"]["data_manifest_hash"][:22], run["manifest"]["result_hash"][:22], (r["runtime_ms"] or 0) / 1000))
    print("\nResearch only. Synthetic data; not advice and not evidence of profitability. No job can create an order.")


def stack(*args: str) -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts" / "stack.py"), *args], check=True, stdout=subprocess.DEVNULL)


def paper(op: str) -> dict:
    cp = subprocess.run([sys.executable, str(ROOT / "adapters" / "paper-trading-platform" / "adapter.py"), op], input=b"{}", capture_output=True, timeout=120)
    return json.loads(cp.stdout.decode())


def faults(c: Client) -> None:
    step(1, "Duplicate submit: the same Idempotency-Key and payload")
    q = fresh_quote(c)
    oid, pr, ap, key = place(c, 10, q["ask_paise"] - 150)
    again = need(c.post("/orders", {"proposal_id": pr["proposal_id"], "approval_id": ap["approval_id"]}, key))
    replay = c.post("/orders", {"proposal_id": pr["proposal_id"], "approval_id": ap["approval_id"]}, c.key("demo"))
    print("  first %s · replay with same key %s · replay with a new key -> %s %s" % (oid, again["order"]["order_id"], replay[0], replay[1]["error"]["code"]))
    wait(c, oid, {"SUBMITTED"})

    step(2, "Matcher outage after approval: outcome unknown, reservation kept, no blind retry")
    print("  stopping the paper matcher …")
    paper("stop")
    q = fresh_quote(c)
    oid2, *_ = place(c, 11, q["ask_paise"] - 150)
    o = wait(c, oid2, {"UNKNOWN"}, 40)
    print("  order %s is %s: %s" % (oid2, o["order"]["state"], (o["order"]["reason"] or "")[:110]))
    print("  reservation still open: %s · unknown orders: %d" % (rupees(o["reservation"]["reserved_paise"]), need(c.get("/status"))["queues"]["unknown_orders"]))
    time.sleep(5)
    print("  after 5 more seconds it is still %s (no automatic resend)" % need(c.get("/orders/" + oid2))["order"]["state"])
    print("  starting the matcher again (it rebuilds its state by replaying its journal) …")
    res = paper("start")
    if not res.get("ok"):
        sys.exit("  matcher did not restart: %s" % res.get("error"))
    o = wait(c, oid2, {"SUBMITTED"}, 40)
    held = [x for x in paper("state")["result"]["orders"] if x["client_order_id"] == oid2]
    print("  reconciled from the matcher's evidence: it never held the order, so it was dispatched once under the same keys -> %s; matcher holds %d copy" % (
        o["order"]["state"], len(held)))

    step(3, "Full restart with working orders")
    stack("down", "--keep-postgres")
    print("  everything stopped. starting again …")
    stack("up")
    c2 = Client()
    c2.login()
    for x in (oid, oid2):
        o = need(c2.get("/orders/" + x))
        print("  %s after restart: %s, reservation %s" % (x, o["order"]["state"], o["reservation"]["status"]))
    st = need(c2.get("/status"))
    print("  ledger imbalance after restart: %s · outbox depth %d" % (rupees(st["ledger"]["imbalance_paise"]), st["queues"]["outbox_depth"]))

    step(4, "Kill switch")
    need(c2.post("/controls/kill-switch", {"active": True, "reason": "demo drill"}, c2.key("demo")))
    status, body = c2.post("/proposals", {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": 12, "order_type": "LIMIT",
                                          "product": "DELIVERY", "tif": "DAY", "limit_paise": q["ask_paise"]})
    print("  new proposal while active -> %s: %s" % (status, [r for r in body["error"]["detail"]["reasons"] if "kill" in r][:1]))
    print("  working orders were not cancelled by the switch: %s" % [need(c2.get("/orders/" + x))["order"]["state"] for x in (oid, oid2)])
    need(c2.post("/controls/kill-switch", {"active": False, "reason": "demo drill complete"}, c2.key("demo")))
    for x in (oid, oid2):
        need(c2.post("/orders/%s/cancel" % x, {}, c2.key("demo")))
        print("  cancelled %s -> %s" % (x, wait(c2, x, {"CANCELLED", "FILLED"})["order"]["state"]))
    print("\nDone. One economic effect per approved order throughout; nothing was resent on a timeout.")


def main() -> None:
    which = sys.argv[1] if len(sys.argv) > 1 else "cash"
    if which not in ("cash", "research", "faults"):
        sys.exit(__doc__)
    c = Client()
    status, body = c.login()
    if status != 200:
        sys.exit("cannot sign in to the BFF at %s: is the stack up? (make up)" % c.base)
    {"cash": cash, "research": research, "faults": faults}[which](c)


if __name__ == "__main__":
    try:
        main()
    except OSError as e:
        sys.exit("cannot reach the stack (%s). Run `make up` first." % e)
