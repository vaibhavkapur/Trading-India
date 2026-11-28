"""Exercise the installed command with private temporary files and an independent INR oracle."""
from decimal import Decimal, ROUND_CEILING
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

exe = Path(sys.argv[1]).resolve()
fixtures = Path("fixtures").resolve()
feed = fixtures / "quotes.jsonl"
config = fixtures / "config.json"
rows = [json.loads(line) for line in feed.read_text().splitlines()]


def run(*args, mode="fixture", failure=None):
    proc = subprocess.run([exe, *args], env={**os.environ, "TRADING_MODE": mode},
                          capture_output=True, check=False)
    status = json.loads(proc.stderr)
    if failure:
        assert proc.returncode and not proc.stdout and status["code"] == failure, status
    else:
        assert proc.returncode == 0 and status["status"] in {"partial", "complete"}, status
    return proc.stdout


def oracle(report):
    by_id = {q["id"]: q for q in rows}
    costs = report["assumptions"]["fees"]
    for event in report["events"]:
        buy = by_id[event["buy"]["quote_id"]]
        sell = by_id[event["sell"]["quote_id"]]
        qty = min(report["assumptions"]["target_shares"], buy["ask_shares"], sell["bid_shares"])
        amounts = [Decimal(qty * buy["ask_paise"]) / 100, Decimal(qty * sell["bid_paise"]) / 100]
        fees = [(amount * costs[side + "_bps"] / 10000).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
                for amount, side in zip(amounts, ("buy", "sell"))]
        gross = amounts[1] - amounts[0]
        assert qty == event["shares"] and gross * 100 == event["gross_paise"]
        assert event["buy"]["fee_paise"] == fees[0] * 100
        assert event["sell"]["fee_paise"] == fees[1] * 100
        assert (gross - sum(fees)) * 100 == event["estimated_net_paise"]


with TemporaryDirectory() as directory:
    os.chdir(directory)
    dest = Path("private.json")
    args = ["replay", "-config", config, "-feed", feed]
    run(*args, "-out", dest)
    baseline = dest.read_bytes()
    assert baseline == run(*args)
    r = json.loads(baseline)
    assert r["schema_version"] == "monitor.report/v1" and r["status"] == "partial"
    assert len(r["events"]) == 8 and len({e["id"] for e in r["events"]}) == 8
    oracle(r)
    metrics = run(*args, "-format", "prometheus").decode()
    assert 'monitor_diagnostics{code="isin_mismatch"} 1' in metrics
    assert "monitor_aligned_pairs 4" in metrics

    local_feed = Path("feed.jsonl")
    custom = ["replay", "-config", config, "-feed", local_feed]
    run(*custom, "-out", dest, failure="source_unavailable")
    local_feed.write_text(json.dumps(rows[0]) + "\n")
    partial = json.loads(run(*custom))
    assert not partial["events"] and partial["status"] == "partial"
    assert partial["statistics"]["venue_coverage"]["BSE"]["max_observed_age_ms"] is None
    assert partial["matched_size_shares"] is None
    local_feed.write_text("\n".join(json.dumps(q) for q in rows[:2]))
    assert json.loads(run(*custom))["status"] == "complete"
    # Failed rerun must preserve the last completely published report.
    for payload, code in [(b"", "source_unavailable"), (b"{", "invalid_input"),
                          (b"x" * 65536, "invalid_input"),
                          (json.dumps(dict(rows[0], submit_order=True)).encode(), "invalid_input"),
                          (json.dumps(rows[0]).encode() + b" {}", "invalid_input")]:
        local_feed.write_bytes(payload)
        run(*custom, "-out", dest, failure=code)
        assert dest.read_bytes() == baseline
    run("place-order", failure="unsupported_capability")
    run(*args, mode="live", failure="permission_denied")
    run(*args, "-format", "orders", failure="unsupported_capability")
    run(*args, "-out", config, failure="invalid_input")
    assert set(os.listdir()) == {"private.json", "feed.jsonl"}
print("CLI checks passed. Decimal reference agrees on all 8 directional observations.")
