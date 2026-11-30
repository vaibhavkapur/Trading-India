#!/usr/bin/env python3
"""E30: clean offline replay of the complete cash-equity demo, twice, from a reset fixture.

Runs the same fixed sequence of user actions against a freshly reset real stack two times and compares the canonical
economic result (terms, fee estimate, fills, charges, cash, positions, ledger totals, reconciliation outcome) and the
scenario manifest hash. Identifiers, wall-clock timestamps and runtime timings are excluded. Writes reports/replay.json.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "e2e"))
sys.path.insert(0, str(ROOT / "orchestrator"))
from client import Client  # noqa: E402
from platform_contracts import canon  # noqa: E402

NSE = "fixture:NSE:CASH:EQ:FIXCO"
ZERODHA = "acct_zerodha_main"
STACK = [sys.executable, str(ROOT / "scripts" / "stack.py")]


def need(result, want=(200, 201, 202)):
    status, body = result
    if status not in want:
        raise SystemExit("unexpected %s: %s" % (status, json.dumps(body)[:500]))
    return body


def run_once() -> dict:
    subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)
    subprocess.run(STACK + ["reset", "--yes-reset-fixture-data"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(STACK + ["up"], check=True, stdout=subprocess.DEVNULL)
    c = Client()
    need(c.login())
    need(c.post("/fixture/advance", {"seconds": 59}))
    snap = need(c.get("/quotes?listing_id=" + NSE))["snapshots"][0]
    q = [x for x in snap["quotes"] if x["source"]["broker"] == "zerodha"][0]
    limit = q["ask_paise"] + 100
    pr = need(c.post("/proposals", {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": 60, "order_type": "LIMIT",
                                    "product": "DELIVERY", "tif": "DAY", "limit_paise": limit}))
    ap = need(c.post("/proposals/%s/approve" % pr["proposal_id"], {"terms_hash": pr["terms_hash"]}, c.key("replay")))
    oid = need(c.post("/orders", {"proposal_id": pr["proposal_id"], "approval_id": ap["approval_id"]}, c.key("replay")))["order"]["order_id"]
    for _ in range(100):
        if need(c.get("/orders/" + oid))["order"]["state"] == "SUBMITTED":
            break
        time.sleep(0.2)
    for _ in range(40):
        need(c.post("/fixture/advance", {"seconds": 1}))
        o = need(c.get("/orders/" + oid))
        if o["order"]["state"] == "FILLED":
            break
    recon = need(c.post("/reconciliation/runs", {"perturb_charge_paise": 3}))
    pf = need(c.get("/portfolios/" + ZERODHA))["paper"]
    st = need(c.get("/status"))
    p = pr["proposal"]
    economic = {
        "scenario_hash": st["scenario_hash"],
        "terms": {k: v for k, v in p["terms"].items()},           # includes scenario-time expiry, which must also reproduce
        "terms_hash": pr["terms_hash"],
        "fee_estimate": p["fee_estimate"], "notional_paise": p["notional_paise"],
        "decisions": [(d["kind"], d["outcome"]) for d in p["decisions"]],
        "lifecycle": [(e["state"], e["cumulative_quantity"]) for e in o["events"]],
        "fills": [(f["quantity"], f["price_paise"], f["executed_at"]) for f in o["fills"]],
        "cash_available_paise": pf["cash"]["available_paise"], "positions": [(h["listing_id"], h["quantity"]) for h in pf["holdings"]],
        "ledger": {k: st["ledger"][k] for k in ("transactions", "entries", "debit_paise", "credit_paise", "imbalance_paise")},
        "reconciliation": {"trades": recon["trades"], "matched": recon["matched"], "case_categories": [x["category"] for x in recon["cases"]]},
        "virtual_now": st["virtual_now"],
    }
    return {"economic": economic, "hash": canon.hash_value(economic)}


def main() -> int:
    a = run_once()
    b = run_once()
    subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)
    same = a["hash"] == b["hash"]
    diff = [k for k in a["economic"] if a["economic"][k] != b["economic"][k]]
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "replay.json").write_text(json.dumps({"identical": same, "first_hash": a["hash"], "second_hash": b["hash"], "differing_fields": diff,
                                                             "excluded": ["identifiers", "wall-clock timestamps", "runtime timings"], "economic_result": a["economic"]}, indent=1) + "\n")
    print("replay 1: %s\nreplay 2: %s\n%s" % (a["hash"], b["hash"], "IDENTICAL economic results" if same else "DIFFERENT: " + ", ".join(diff)))
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
