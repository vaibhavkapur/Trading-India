"""Exercise the shipped CLI and REST handler against a new journal."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT/".local/imaster"
FIRST = ROOT/"fixtures/2026-11-20/manifest.json"
SECOND = ROOT/"fixtures/2026-11-27/manifest.json"


def exercise(tmp, postgres):
    env = dict(os.environ, TRADING_MODE="fixture", IM_STORE="postgres" if postgres else "file",
               IM_DATA_DIR=str(tmp/"journal"))

    def cli(*args, error=None):
        proc = subprocess.run([BIN, *args], env=env, capture_output=True, text=True, timeout=35)
        data = json.loads(proc.stdout) if proc.stdout else None
        if error:
            assert proc.returncode != 0 and data["error"]["code"] == error, (args, data)
        elif proc.returncode:
            raise RuntimeError(data or proc.stderr)
        return data

    def get(path, status=200):
        result = cli("request", path)
        assert result["status"] == status, (path, result)
        return result["body"]

    cli("init")
    # This scenario starts with an empty journal, including the isolated PG test DB.
    get("/health", 503)
    first = cli("review", FIRST)
    assert first["status"] == "ready"
    cli("apply", FIRST, first["review_id"])
    second = cli("review", SECOND)
    cli("apply", SECOND, second["review_id"])
    repeat = cli("apply", SECOND)["status"]
    assert repeat == "unchanged"
    ambiguous = get("/v1/instruments?symbol=LOTUSFIX&as_of=2026-11-27", 409)
    venues = [i["exchange"] for i in ambiguous["result"]["candidates"]]
    assert venues == ["BSE", "NSE"]
    token = "/v1/mappings?broker=zerodha&token=77&as_of="
    old, new = [get(token+date) for date in ("2026-11-26", "2026-11-27")]
    symbols = [r["candidates"][0]["symbol"] for r in (old,new)]
    assert symbols == ["OLDFIX", "NEWFIX"]
    assert old["mappings"][0]["valid_to"] == new["mappings"][0]["valid_from"] == "2026-11-27"
    expired = get("/v1/mappings?broker=zerodha&token=92&as_of=2026-11-24")
    assert expired["candidates"][0]["strike_inr"] == "100"
    assert expired["mappings"][0]["valid_to"] == "2026-11-25"
    expiry_error = get("/v1/mappings?broker=zerodha&token=92&as_of=2026-11-25", 404)
    rename = [get("/v1/mappings?broker=zerodha&token=43&as_of="+d)["candidates"][0]
              for d in ("2026-11-20","2026-11-27")]
    assert rename[0]["id"] == rename[1]["id"] and rename[0]["symbol"] != rename[1]["symbol"]
    invalid = {}
    for column in ["LOT_SIZE", "TICK_SIZE"]:
        case = tmp/column
        shutil.copytree(SECOND.parent, case)
        path = case/"dhan.csv"
        lines = path.read_text().splitlines()
        values = lines[1].split(",")
        values[lines[0].split(",").index(column)] = "0"
        lines[1] = ",".join(values)
        path.write_text("\n".join(lines)+"\n")
        manifest = json.loads(SECOND.read_text())
        next(s for s in manifest["sources"] if s["broker"] == "dhan")["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        (case/"manifest.json").write_text(json.dumps(manifest))
        invalid[column] = cli("apply", case/"manifest.json", error="INVALID_INPUT")["error"]["code"]
    # A missing fourth file must not change the last accepted revision.
    partial = tmp/"partial"
    shutil.copytree(SECOND.parent, partial, ignore=shutil.ignore_patterns("upstox.json"))
    cli("apply", partial/"manifest.json", error="SOURCE_UNAVAILABLE")
    health = get("/health")
    assert health["snapshots"] == 2 and get(token+"2026-11-27")["revision"] == second["revision"]
    return {
        "schema_version": 1, "mode": "fixture", "status": "passed", "store": env["IM_STORE"],
        "live_broker_verification": "unverified",
        "revisions": [first["revision"], second["revision"]], "source_rows_latest": health["source_rows"],
        "refresh_diff": dict(sorted(Counter(c["kind"] for c in second["changes"]).items())),
        "rerun": repeat, "same_symbol_venues": venues, "ambiguous_lookup": ambiguous["error"]["code"],
        "zerodha_token_77": dict(zip(["2026-11-26", "2026-11-27"], symbols)),
        "invalid_specs": invalid, "missing_source": "SOURCE_UNAVAILABLE",
        "option_last_valid_date": "2026-11-24", "option_next_day": expiry_error["error"]["code"],
        "rename": [{"symbol": i["symbol"], "id": i["id"], "tick_inr": i["contract_spec"]["tick_inr"]} for i in rename],
        "performance": cli("benchmark"),
        "assumptions": ["Complete synthetic snapshots", "Effective dates in Asia/Kolkata",
                        "Expiry day inclusive", "Amounts in INR, lot in instrument units",
                        "Benchmark measures in-memory lookup after journal load"],
    }


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run the verification with Python assertions enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    parser.add_argument("--isolated-postgres", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        result = exercise(Path(directory), args.isolated_postgres)
    output = json.dumps(result, indent=2)+"\n"
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(output)
    print(output, end="")
