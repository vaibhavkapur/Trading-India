#!/usr/bin/env python3
"""Backup and restore drill on the real fixture stack. Writes reports/restore-drill.json.

  1. reset, start, run the cash workflow (order, four fills, ledger, reconciliation, audit chain)
  2. stop; back up the database (pg_dump, custom format) and the component run state (tar)
  3. destroy the fixture state exactly as `make reset-fixture` does
  4. restore both, with the stack still down, and compare every flagship table with its pre-backup content
  5. start; compare what the API reports with what it reported before; verify the audit chain and the ledger
  6. carry on working: preview a new order against the restored state

The drill wipes FIXTURE state only and refuses any other mode. The backup contains synthetic fixture data; it is
written under .run/backup/ (not tracked). Secrets (.run/secrets.env) are not part of the backup and are not
touched: a real restore needs the same approval and service keys, or stored approvals and signatures do not verify.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests" / "e2e"))
import replay_check  # noqa: E402
import stack  # noqa: E402
from client import Client  # noqa: E402

STACK = [sys.executable, str(ROOT / "scripts" / "stack.py")]
SCHEMAS = ("identity", "reference", "workflow", "ledger", "analytics", "operations")
NSE = "fixture:NSE:CASH:EQ:FIXCO"
ZERODHA = "acct_zerodha_main"


def psql(env: dict, db: str, sql: str) -> str:
    cp = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "iatp", "-d", db, "-AtqX", "-v", "ON_ERROR_STOP=1", "-c", sql],
                        cwd=ROOT, env=env, capture_output=True, text=True)
    if cp.returncode != 0:
        raise SystemExit("psql failed: " + cp.stderr.strip()[-800:])
    return cp.stdout


def table_digests(env: dict) -> dict:
    """Row count and an order-independent content digest of every table in the flagship's schemas."""
    names = psql(env, "iatp_fixture", "SELECT table_schema || '.' || table_name FROM information_schema.tables WHERE table_schema IN (%s) "
                 "AND table_type='BASE TABLE' ORDER BY 1" % ",".join("'%s'" % s for s in SCHEMAS)).split()
    names.append("public.schema_migrations")
    out = {}
    for t in names:
        row = psql(env, "iatp_fixture", "SELECT count(*) || ' ' || COALESCE(md5(string_agg(md5(t::text), '' ORDER BY md5(t::text))), 'empty') FROM %s t" % t).split()
        out[t] = {"rows": int(row[0]), "digest": row[1]}
    return out


def api_view(c: Client) -> dict:
    def get(path):
        for attempt in range(5):
            status, body = c.get(path)
            if status == 200 and isinstance(body, dict):
                return body
            if status != 429 and not (status == 200 and attempt < 4):
                break
            time.sleep(1)       # rate limited, or a truncated body while a service is still settling after start
        raise SystemExit("GET %s -> %s %s" % (path, status, json.dumps(body)[:300]))
    st = get("/status")
    orders = get("/orders")["orders"]
    detail = [get("/orders/" + o["order_id"]) for o in orders]
    audits = {}
    for o in orders:
        a = get("/audit/" + o["correlation_id"])
        audits[o["order_id"]] = {"chain_verified": a.get("chain_verified"), "records": len(a.get("records") or a.get("events") or [])}
    return {
        "ledger": st["ledger"], "market_cursor": st["market_cursor"], "virtual_now": st["virtual_now"], "scenario_hash": st["scenario_hash"],
        "kill_switch": st.get("kill_switch"),
        "orders": [{k: o[k] for k in ("order_id", "state", "version", "quantity", "cumulative_quantity", "limit_paise", "approval_id")} for o in orders],
        "events": [[(e["version"], e["state"], e["cumulative_quantity"]) for e in d["events"]] for d in detail],
        "fills": [[(f["execution_id"], f["quantity"], f["price_paise"]) for f in d["fills"]] for d in detail],
        "reservations": [d.get("reservation") for d in detail],
        # snapshot_id is a fresh random id on every read, so it is not part of the comparison
        "paper_portfolio": {k: v for k, v in get("/portfolios/" + ZERODHA)["paper"].items() if k != "snapshot_id"},
        "proposals": [(p["proposal_id"], p["status"], p["terms_hash"]) for p in get("/proposals")["proposals"]],
        "cases": sorted((x.get("category"), x.get("status")) for x in get("/cases").get("cases", [])) if c.get("/cases")[0] == 200 else None,
        "audit": audits,
    }


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    env = stack.base_env()
    if env["TRADING_MODE"] != "fixture":
        sys.exit("the restore drill only ever runs in fixture mode")
    scenario_run = stack.RUN / env["IATP_SCENARIO"]
    backup = stack.RUN / "backup"
    shutil.rmtree(backup, ignore_errors=True)
    backup.mkdir(parents=True)
    report = {"started_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "fixture", "data": "synthetic fixture", "steps": []}

    def step(name, **kw):
        report["steps"].append(dict(step=name, **kw))
        print("  %-52s %s" % (name, kw.get("result", "")), flush=True)

    # 1. produce state worth restoring
    replay_check.run_once()
    c = Client()
    c.login()
    before_api = api_view(c)
    step("workflow run on a reset stack", result="%d order(s), %d ledger entries" % (len(before_api["orders"]), before_api["ledger"]["entries"]))
    if not before_api["orders"] or before_api["ledger"]["imbalance_paise"] != 0:
        sys.exit("the workflow did not produce a balanced ledger with an order; nothing meaningful to back up")

    # 2. stop everything but PostgreSQL, then back up
    subprocess.run(STACK + ["down", "--keep-postgres"], check=True, stdout=subprocess.DEVNULL)
    before_db = table_digests(env)
    dump = backup / "iatp_fixture.dump"
    t = time.time()
    with dump.open("wb") as f:
        subprocess.run(["docker", "compose", "exec", "-T", "postgres", "pg_dump", "-U", "iatp", "-Fc", "iatp_fixture"], cwd=ROOT, env=env, check=True, stdout=f)
    tarball = backup / "run-state.tgz"
    with tarfile.open(tarball, "w:gz") as tf:
        tf.add(scenario_run, arcname=scenario_run.name)
    step("backup taken (pg_dump -Fc, run-state tar)", result="%d + %d bytes in %.1fs" % (dump.stat().st_size, tarball.stat().st_size, time.time() - t),
         dump_sha256=sha256(dump), run_state_sha256=sha256(tarball), tables=len(before_db), rows=sum(v["rows"] for v in before_db.values()))

    # 3. destroy
    subprocess.run(STACK + ["reset", "--yes-reset-fixture-data"], check=True, stdout=subprocess.DEVNULL)
    gone = psql(env, "postgres", "SELECT count(*) FROM pg_database WHERE datname='iatp_fixture'").strip() == "0" and not scenario_run.exists()
    step("fixture state destroyed (database dropped, run state removed)", result="confirmed" if gone else "NOT destroyed")
    if not gone:
        sys.exit("destroy step did not remove the state; the drill would prove nothing")

    # 4. restore, stack still down, and compare table by table
    t = time.time()
    with dump.open("rb") as f:
        cp = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "pg_restore", "-U", "iatp", "-d", "postgres", "--create", "--exit-on-error"],
                            cwd=ROOT, env=env, stdin=f, capture_output=True)
    if cp.returncode != 0:
        sys.exit("pg_restore failed: " + cp.stderr.decode()[-800:])
    with tarfile.open(tarball) as tf:
        for m in tf.getmembers():       # our own archive, but never extract outside the run directory
            target = (stack.RUN / m.name).resolve()
            if not str(target).startswith(str(stack.RUN.resolve()) + os.sep) or m.issym() or m.islnk():
                sys.exit("refusing archive member " + m.name)
        tf.extractall(stack.RUN)
    after_db = table_digests(env)
    differing = sorted(t for t in set(before_db) | set(after_db) if before_db.get(t) != after_db.get(t))
    step("restored; every table compared with its pre-backup content", result="identical" if not differing else "DIFFERENT: " + ", ".join(differing),
         seconds=round(time.time() - t, 1), differing_tables=differing)

    # 5. start and compare what the API reports
    subprocess.run(STACK + ["up"], check=True, stdout=subprocess.DEVNULL)
    c = Client()
    c.login()
    after_api = api_view(c)
    api_diff = sorted(k for k in before_api if before_api[k] != after_api[k])
    chains = all(a["chain_verified"] is True for a in after_api["audit"].values())
    step("stack restarted on the restored state; API view compared", result="identical" if not api_diff else "DIFFERENT: " + ", ".join(api_diff), differing_fields=api_diff,
         differences={k: {"before": before_api[k], "after": after_api[k]} for k in api_diff})
    step("audit chain verified and ledger balanced after restore", result="yes" if chains and after_api["ledger"]["imbalance_paise"] == 0 else "NO",
         chain_verified=chains, ledger_imbalance_paise=after_api["ledger"]["imbalance_paise"])

    # 6. keep working on the restored state: the next preview must see the restored cash, position and reservations
    c.post("/fixture/advance", {"events": 12})
    snap = c.get("/quotes?listing_id=" + NSE)[1]["snapshots"][0]
    q = [x for x in snap["quotes"] if x["source"]["broker"] == "zerodha"][0]
    status, body = c.post("/proposals", {"account_ref": ZERODHA, "listing_id": NSE, "side": "BUY", "quantity": 5, "order_type": "LIMIT", "product": "DELIVERY",
                                         "tif": "DAY", "limit_paise": q["ask_paise"] or q["bid_paise"]})
    carried_on = status in (201, 422)   # 422 is a deterministic rejection (for example a stale quote at the end of the stream), still a working pipeline
    reasons = (body.get("error") or {}).get("detail", {}).get("reasons") if status == 422 else None
    step("new preview against the restored state", result="accepted for approval" if status == 201 else "rejected by checks: %s" % reasons if status == 422 else "FAILED %s" % status,
         http_status=status)
    subprocess.run(STACK + ["down", "--keep-postgres"], check=False, stdout=subprocess.DEVNULL)

    report["passed"] = bool(gone and not differing and not api_diff and chains and after_api["ledger"]["imbalance_paise"] == 0 and carried_on)
    report["not_covered"] = ["Secrets are kept in place, not restored from a backup.", "Point-in-time recovery and off-host copies are not exercised.",
                             "Only fixture mode; the backup holds synthetic data."]
    report["tables"] = before_db
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "restore-drill.json").write_text(json.dumps(report, indent=1) + "\n")
    print("restore drill: %s" % ("PASSED" if report["passed"] else "FAILED"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
