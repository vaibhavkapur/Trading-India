"""Generate machine-readable and Markdown validation reports (`make report`)."""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
from portfolio_intel.adapters.live_guard import BROKER_CAPABILITY_MATRIX
from portfolio_intel.config import Settings
from portfolio_intel.domain.models import CoverageStatus, ScenarioShock
from portfolio_intel.errors import ErrorCode
from portfolio_intel.observability import redact_value
from portfolio_intel.services.cli import render_markdown_summary
from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService


def _benchmark_baseline(svc: PortfolioIntelligenceService, iterations: int = 50) -> dict[str, Any]:
    latencies_ms: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        svc.generate_report(scenario="baseline")
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    latencies_ms.sort()
    p95_idx = min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))
    return {
        "workload": (
            "4 synthetic brokers (5 ISINs, 8 holdings, 2 NFO derivatives, 4 cash snapshots)"
        ),
        "iterations": iterations,
        "seed": "deterministic-fixture-v1",
        "environment": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
        "units": "milliseconds",
        "min_ms": round(latencies_ms[0], 3),
        "median_ms": round(statistics.median(latencies_ms), 3),
        "mean_ms": round(statistics.mean(latencies_ms), 3),
        "p95_ms": round(latencies_ms[p95_idx], 3),
        "max_ms": round(latencies_ms[-1], 3),
        "observed_local_target_p95_ms": 50.0,
    }


def build_validation_report(project_root: Path) -> dict[str, Any]:
    settings = Settings.from_env(base_dir=project_root)
    svc = PortfolioIntelligenceService(
        settings=settings,
        adapter=FixturePortfolioAdapter(settings.fixture_dir),
    )
    expected = json.loads(
        (settings.fixture_dir / "expected" / "baseline.json").read_text(encoding="utf-8")
    )["hand_calculated_totals"]

    baseline = svc.generate_report(scenario="baseline")
    unavailable = svc.generate_report(scenario="unavailable_broker")
    duplicate = svc.generate_report(scenario="duplicate_ids")
    missing_cost = svc.generate_report(scenario="missing_cost_basis")
    shock_res = svc.run_shock(
        ScenarioShock(name="Broad -10% Equity Drawdown", default_equity_shock_pct=Decimal("-10")),
        scenario="baseline",
    )

    b_exp = baseline.exposure
    d_exp = duplicate.exposure
    m_exp = missing_cost.exposure
    u_exp = unavailable.exposure

    # Verify all 5 project-specific acceptance criteria
    synphar_mc = next(h for h in m_exp.holdings if h.isin == "INE904SYN010")
    syntech_mc = next(h for h in m_exp.holdings if h.isin == "INE902SYN014")

    acceptance_checks = {
        "duplicate_holding_identifiers_do_not_double_count": {
            "passed": (
                d_exp.total_equity_holdings_inr == b_exp.total_equity_holdings_inr
                and d_exp.total_free_equity_inr == b_exp.total_free_equity_inr
                and any(g.code == ErrorCode.DUPLICATE_HOLDING_ID for g in d_exp.data_gaps)
            ),
            "baseline_equity_inr": str(b_exp.total_equity_holdings_inr),
            "duplicate_scenario_equity_inr": str(d_exp.total_equity_holdings_inr),
            "deduplicated_gap_count": sum(
                1 for g in d_exp.data_gaps if g.code == ErrorCode.DUPLICATE_HOLDING_ID
            ),
        },
        "missing_cost_basis_cannot_become_zero": {
            "passed": (
                synphar_mc.total_cost_basis_inr is None
                and synphar_mc.unrealized_pnl_inr is None
                and syntech_mc.total_cost_basis_inr is None
                and syntech_mc.unrealized_pnl_inr is None
                and m_exp.pnl_summary.known_cost_basis_inr == Decimal("703500.00")
                and m_exp.pnl_summary.known_unrealized_pnl_inr == Decimal("82500.00")
            ),
            "known_cost_basis_inr": str(m_exp.pnl_summary.known_cost_basis_inr),
            "known_unrealized_pnl_inr": str(m_exp.pnl_summary.known_unrealized_pnl_inr),
            "missing_cost_basis_isins": list(m_exp.pnl_summary.missing_cost_basis_isins),
        },
        "cash_and_pledged_holdings_distinguished": {
            "passed": (
                b_exp.total_free_equity_inr == Decimal(expected["total_free_equity_inr"])
                and b_exp.total_pledged_equity_inr == Decimal(expected["total_pledged_equity_inr"])
                and b_exp.total_available_cash_inr == Decimal(expected["total_available_cash_inr"])
                and b_exp.total_derivatives_gross_notional_inr
                == Decimal(expected["total_derivatives_gross_notional_inr"])
            ),
            "free_equity_inr": str(b_exp.total_free_equity_inr),
            "pledged_equity_inr": str(b_exp.total_pledged_equity_inr),
            "available_cash_inr": str(b_exp.total_available_cash_inr),
            "derivatives_gross_notional_inr": str(b_exp.total_derivatives_gross_notional_inr),
        },
        "exposure_matches_hand_calculated_fixtures": {
            "passed": (
                str(b_exp.total_equity_holdings_inr) == expected["total_equity_holdings_inr"]
                and str(b_exp.total_cash_and_equity_inr) == expected["total_cash_and_equity_inr"]
                and str(b_exp.pnl_summary.known_cost_basis_inr) == expected["known_cost_basis_inr"]
                and str(b_exp.pnl_summary.known_unrealized_pnl_inr)
                == expected["known_unrealized_pnl_inr"]
                and [o.isin for o in b_exp.holdings_overlap] == expected["overlap_isins"]
            ),
            "expected_equity_inr": expected["total_equity_holdings_inr"],
            "observed_equity_inr": str(b_exp.total_equity_holdings_inr),
            "expected_pnl_inr": expected["known_unrealized_pnl_inr"],
            "observed_pnl_inr": str(b_exp.pnl_summary.known_unrealized_pnl_inr),
        },
        "unavailable_broker_marked_partial": {
            "passed": (
                u_exp.coverage_status == CoverageStatus.PARTIAL
                and u_exp.available_accounts == 3
                and u_exp.expected_accounts == 4
                and "dhan:dh-demo" in u_exp.unavailable_accounts
                and any(g.code == ErrorCode.BROKER_UNAVAILABLE for g in u_exp.data_gaps)
            ),
            "coverage_status": u_exp.coverage_status.value,
            "available_accounts": u_exp.available_accounts,
            "unavailable_accounts": list(u_exp.unavailable_accounts),
        },
    }

    all_passed = all(item["passed"] for item in acceptance_checks.values())
    benchmark = _benchmark_baseline(svc, iterations=50)

    report_payload: dict[str, Any] = {
        "schema_version": "pia.validation_report.v1",
        "generated_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "execution_mode": settings.trading_mode,
        "live_broker_tests": (
            "UNVERIFIED (offline synthetic fixtures only; no live broker calls performed)"
        ),
        "all_acceptance_checks_passed": all_passed,
        "acceptance_checks": acceptance_checks,
        "benchmark": benchmark,
        "broker_capability_matrix": BROKER_CAPABILITY_MATRIX,
        "assumptions_summary": [
            "All inputs are synthetic Indian-market fixtures with valid ISO 6166 ISINs.",
            "Monetary values use exact Decimal INR quantized to paise (0.01).",
            "Timestamps are stored in UTC and formatted in Asia/Kolkata (IST) for presentation.",
            "Live broker endpoints are unverified in CI and fail closed without explicit consent.",
            "Explanations are read-only and verified against computed EvidenceFact records.",
        ],
        "scenarios": {
            "baseline": baseline.model_dump(mode="json"),
            "unavailable_broker": unavailable.model_dump(mode="json"),
            "duplicate_ids": duplicate.model_dump(mode="json"),
            "missing_cost_basis": missing_cost.model_dump(mode="json"),
        },
        "sample_shock": shock_res.model_dump(mode="json"),
    }
    return redact_value(report_payload)


def main() -> int:
    parser = argparse.ArgumentParser(description="Export redacted validation report.")
    parser.add_argument("--output", type=Path, default=Path("reports/validation_report.json"))
    parser.add_argument("--markdown", type=Path, default=Path("reports/validation_report.md"))
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parents[1]
    report = build_validation_report(project_root)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Also write human-readable Markdown validation report
    settings = Settings.from_env(base_dir=project_root)
    svc = PortfolioIntelligenceService(
        settings=settings,
        adapter=FixturePortfolioAdapter(settings.fixture_dir),
    )
    baseline_rep = svc.generate_report(scenario="baseline")
    degraded_rep = svc.generate_report(scenario="unavailable_broker")

    md_lines = [
        "# Indian Portfolio Intelligence Agent — Redacted Validation Report",
        "",
        f"- **Generated (UTC):** `{report['generated_at_utc']}`",
        f"- **Execution Mode:** `{report['execution_mode']}`",
        f"- **Live Broker Tests:** {report['live_broker_tests']}",
        f"- **All Acceptance Checks Passed:** `{report['all_acceptance_checks_passed']}`",
        "",
        "## Acceptance Gate Results",
        "",
        "| Check | Passed | Key Evidence |",
        "|---|---|---|",
    ]
    for name, details in report["acceptance_checks"].items():
        evidence = ", ".join(f"{k}={v}" for k, v in details.items() if k != "passed")
        md_lines.append(f"| `{name}` | `{details['passed']}` | {evidence} |")

    bm = report["benchmark"]
    md_lines.extend(
        [
            "",
            "## Performance Evidence (Synthetic Workload)",
            "",
            f"- **Workload:** {bm['workload']}",
            f"- **Iterations:** {bm['iterations']} (seed: `{bm['seed']}`)",
            (
                f"- **Environment:** Python {bm['environment']['python_version']} "
                f"on {bm['environment']['platform']}"
            ),
            (
                f"- **Latency (ms):** min={bm['min_ms']}, median={bm['median_ms']}, "
                f"mean={bm['mean_ms']}, p95={bm['p95_ms']}, max={bm['max_ms']}"
            ),
            "",
            "---",
            "",
            render_markdown_summary(baseline_rep),
            "",
            "---",
            "",
            render_markdown_summary(degraded_rep),
        ]
    )
    args.markdown.parent.mkdir(parents=True, exist_ok=True)
    args.markdown.write_text("\n".join(md_lines), encoding="utf-8")

    if not report["all_acceptance_checks_passed"]:
        print("FAIL: One or more acceptance checks failed.")
        return 1
    print(f"OK: Validation report written to {args.output} and {args.markdown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
