#!/usr/bin/env python3
"""Reproducible offline demo and machine-readable validation report generator."""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / ".local" / "recon"


def run_cli(*args):
    cmd = [str(BIN), *args]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if res.returncode != 0:
        sys.stderr.write(f"Command failed: {' '.join(cmd)}\n{res.stderr}\n")
        sys.exit(res.returncode)
    return json.loads(res.stdout)


def main():
    parser = argparse.ArgumentParser(description="Run reproducible reconciliation demo and export machine-readable report.")
    parser.add_argument("--out", help="Optional path to write machine-readable report JSON")
    parser.add_argument("--export-audit", help="Optional path to write tamper-evident audit bundle JSON")
    parser.add_argument("--export-csv", help="Optional path to write breaks CSV export")
    args = parser.parse_args()

    data_dir = ROOT / ".local" / "demo-data"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    cal_path = "fixtures/calendars/nse_bse_2026_v1.json"
    common = ["--data-dir", str(data_dir), "--calendar", cal_path, "--mode", "fixture", "--fee-tolerance", "0.0500"]

    # 1. Ingest synthetic Indian statements (CSV trades, PDF-text contract note, CSV contract note, CSV cash ledger)
    ing_trades_1 = run_cli("ingest-trades", *common, "--file", "fixtures/statements/zerodha_trades_2026-11.csv")
    # 2. Prove idempotency on duplicate statement import
    ing_trades_dup = run_cli("ingest-trades", *common, "--file", "fixtures/statements/zerodha_trades_2026-11.csv")
    ing_cn_pdf = run_cli("ingest-contract-note", *common, "--file", "fixtures/statements/zerodha_contract_note_2026-11-23.txt", "--format", "pdf_text")
    ing_cn_csv = run_cli("ingest-contract-note", *common, "--file", "fixtures/statements/zerodha_contract_note_2026-11-20_26.csv", "--format", "csv")
    ing_cash = run_cli("ingest-cash-ledger", *common, "--file", "fixtures/statements/zerodha_cash_ledger_2026-11.csv")

    # 3. Execute reconciliation as of 2026-11-26 (IST)
    recon_run = run_cli("run", *common, "--as-of", "2026-11-26")

    # 4. Append immutable review evidence to the classified fee rounding break
    rounding_break = next(b for b in recon_run["breaks"] if b["category"] == "FEE_ROUNDING_DIFF")
    review_res = run_cli(
        "review", *common,
        "--break-id", rounding_break["break_id"],
        "--reviewer", "demo-ops-reviewer",
        "--action", "CLASSIFY_ROUNDING",
        "--note", "Verified +0.0300 INR statutory rounding delta within 0.0500 INR tolerance on CN-2026-1123-001",
    )

    # 5. Export tamper-evident audit bundle
    audit_bundle = run_cli("export", *common, "--format", "json")
    if args.export_audit:
        out_audit = Path(args.export_audit)
        out_audit.parent.mkdir(parents=True, exist_ok=True)
        out_audit.write_text(json.dumps(audit_bundle, indent=2) + "\n")
    if args.export_csv:
        subprocess.run(
            [str(BIN), "export", *common, "--format", "csv", "--out", args.export_csv],
            cwd=ROOT, check=True,
        )

    # 6. Run seeded performance & exact-decimal accuracy benchmark
    bench = run_cli("benchmark", "--calendar", cal_path, "--trades", "2500", "--seed", "20261128")
    health = run_cli("health", *common)

    # Build scenario verification assertions
    partial_break = next(b for b in recon_run["breaks"] if b["category"] == "PARTIAL_MATCH")
    fee_mismatch = next(b for b in recon_run["breaks"] if b["category"] == "FEE_MISMATCH")
    rel_ob = next(o for o in recon_run["obligations"] if o["symbol"] == "RELIANCE")
    itc_ob = next(o for o in recon_run["obligations"] if o["symbol"] == "ITC")
    bal = recon_run["balances"][0]

    report = {
        "project": "07/30 — Indian Trade Settlement & Reconciliation Engine",
        "schema_version": recon_run["schema_version"],
        "execution_mode": recon_run["execution_mode"],
        "broker_live_tests": "UNVERIFIED (offline synthetic fixture mode only; no live broker accounts accessed)",
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "go": bench["environment"]["go_version"],
            "cpus": bench["environment"]["cpus"],
        },
        "assumptions": [
            "Monetary values use fixed-point int64 scaled by 10^4 (0.0001 INR); unknown values preserved as JSON null, never coerced to zero.",
            "All timestamps persisted in UTC; settlement calendar and as_of_date evaluated in Asia/Kolkata.",
            "Fee rounding tolerance configured at 0.0500 INR; differences within tolerance classified as FEE_ROUNDING_DIFF (LOW), never silently dropped.",
            "Engine is strictly read-only: automatic balancing trades and historical ledger overwrites fail closed.",
            "Settlement calendar NSE-BSE-CAL-2026.1 is a synthetic fixture and must be verified against official NSE/BSE circulars before live read-only use.",
        ],
        "scenarios_verified": {
            "duplicate_statement_import_idempotent": {
                "passed": (not ing_trades_1["duplicate"]) and ing_trades_dup["duplicate"] and ing_trades_dup["records_persisted"] == 0,
                "source_sha256": ing_trades_1["artifact"]["content_sha256"],
                "first_import_persisted": ing_trades_1["records_persisted"],
                "second_import_persisted": ing_trades_dup["records_persisted"],
            },
            "partial_match_creates_visible_break": {
                "passed": partial_break["symbol"] == "INFY" and partial_break["expected_quantity"] == 100 and partial_break["observed_quantity"] == 60,
                "break_id": partial_break["break_id"],
                "expected_quantity": partial_break["expected_quantity"],
                "observed_quantity": partial_break["observed_quantity"],
                "gross_variance_inr": partial_break["variance"],
            },
            "settlement_holiday_moves_due_date": {
                "passed": rel_ob["due_date"] == "2026-11-25" and itc_ob["due_date"] == "2026-11-30",
                "calendar_version": recon_run["calendar_version"],
                "reliance_trade_to_due": f"{rel_ob['trade_date']} -> {rel_ob['due_date']}",
                "reliance_shifts": rel_ob.get("holiday_shifts", []),
                "itc_trade_to_due": f"{itc_ob['trade_date']} -> {itc_ob['due_date']}",
                "itc_shifts": itc_ob.get("holiday_shifts", []),
            },
            "fee_rounding_differences_classified": {
                "passed": rounding_break["variance"] == "0.0300" and fee_mismatch["variance"] == "12.5000",
                "rounding_break_symbol": rounding_break["symbol"],
                "rounding_variance_inr": rounding_break["variance"],
                "fee_mismatch_symbol": fee_mismatch["symbol"],
                "fee_mismatch_variance_inr": fee_mismatch["variance"],
            },
            "immutable_evidence_and_audit_export": {
                "passed": audit_bundle["evidence_chain_valid"] and bool(audit_bundle["payload_sha256"]),
                "evidence_entry_hash": review_res["evidence"]["entry_hash"],
                "break_status_after_review": review_res["status"],
                "audit_bundle_sha256": audit_bundle["payload_sha256"],
            },
        },
        "reconciliation_summary": {
            "run_id": recon_run["run_id"],
            "as_of_date": recon_run["as_of_date"],
            "trades_evaluated": recon_run["trades_evaluated"],
            "contract_lines_evaluated": recon_run["contract_lines_evaluated"],
            "cash_entries_evaluated": recon_run["cash_entries_evaluated"],
            "exact_matches": recon_run["exact_matches"],
            "partial_matches": recon_run["partial_matches"],
            "total_breaks": recon_run["total_breaks"],
            "breaks_by_category": recon_run["breaks_by_category"],
            "balances": bal,
        },
        "benchmark_evidence": bench,
        "health": health,
    }

    # Verify all required scenario assertions passed before emitting final report
    failed_scenarios = [k for k, v in report["scenarios_verified"].items() if not v.get("passed")]
    if failed_scenarios:
        sys.stderr.write(f"Scenario verification failed: {failed_scenarios}\n")
        sys.exit(1)

    rendered = json.dumps(report, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n")
    print(rendered)


if __name__ == "__main__":
    main()
