"""CLI entrypoint for offline demo, analysis, shock simulation, and report export."""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path

from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
from portfolio_intel.config import Settings
from portfolio_intel.domain.models import PortfolioReport, ScenarioShock
from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService


def render_markdown_summary(report: PortfolioReport) -> str:
    exp = report.exposure
    expl = report.explanation
    lines: list[str] = [
        f"# Portfolio Intelligence Report — `{report.scenario}`",
        "",
        f"- **Report ID:** `{report.report_id}`",
        f"- **Correlation ID:** `{report.correlation_id}`",
        f"- **Execution Mode:** `{report.execution_mode.value}`",
        f"- **As-Of (IST):** `{exp.as_of_ist}` (UTC: `{exp.as_of.isoformat()}`)",
        f"- **Coverage:** `{exp.coverage_status.value}` "
        f"({exp.available_accounts}/{exp.expected_accounts} accounts)",
        f"- **Explanation Grounding Verified:** `{expl.grounded_verified}` (`{expl.provider}`)",
        "",
        "## Capital Breakdown (Strict Separation)",
        "",
        "| Bucket | Value (INR) | Notes |",
        "|---|---:|---|",
        f"| Free Equity Holdings | {exp.total_free_equity_inr} | Unencumbered delivery shares |",
        (
            f"| Pledged Equity Holdings | {exp.total_pledged_equity_inr} "
            "| Collateralized delivery shares |"
        ),
        f"| **Total Valued Equity** | **{exp.total_equity_holdings_inr}** | Free + Pledged |",
        f"| Available Cash | {exp.total_available_cash_inr} | Distinct from holdings & pledged |",
        f"| Utilized Margin | {exp.total_utilized_margin_inr} | Broker margin blocked |",
        (
            f"| **Cash + Equity Total** | **{exp.total_cash_and_equity_inr}** "
            "| Excludes F&O notional |"
        ),
        (
            f"| Open F&O Gross Notional | {exp.total_derivatives_gross_notional_inr} "
            "| Separate derivatives bucket |"
        ),
        (
            f"| Open F&O Net Notional | {exp.total_derivatives_net_notional_inr} "
            "| Signed derivatives exposure |"
        ),
        "",
        "## Consolidated Equity Holdings (Merged by Valid ISIN)",
        "",
        (
            "| ISIN | Symbol | Sector | Free | Pledged | Total | Value (INR) "
            "| Cost Basis (INR) | P&L (INR) | Accounts |"
        ),
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for h in exp.holdings:
        val_str = (
            str(h.valuation.market_value_inr)
            if h.valuation.market_value_inr is not None
            else "UNKNOWN"
        )
        cost_str = str(h.total_cost_basis_inr) if h.total_cost_basis_inr is not None else "UNKNOWN"
        pnl_str = str(h.unrealized_pnl_inr) if h.unrealized_pnl_inr is not None else "UNKNOWN"
        lines.append(
            f"| `{h.isin}` | {h.primary_symbol} | {h.sector} | {h.free_quantity} | "
            f"{h.pledged_quantity} | {h.total_quantity} | {val_str} | {cost_str} | {pnl_str} | "
            f"{', '.join(h.accounts)} |"
        )

    lines.extend(["", "## Holdings Overlap Across Accounts", ""])
    if exp.holdings_overlap:
        lines.extend(
            [
                "| ISIN | Symbol | Accounts | Venues | Total Qty | Value (INR) | Split |",
                "|---|---|---:|---|---:|---:|---|",
            ]
        )
        for ov in exp.holdings_overlap:
            split = ", ".join(f"{k}: {v}" for k, v in ov.per_account_quantities.items())
            venues = ", ".join(v.value for v in ov.venues)
            lines.append(
                f"| `{ov.isin}` | {ov.primary_symbol} | {ov.account_count} | {venues} | "
                f"{ov.total_quantity} | {ov.total_market_value_inr} | {split} |"
            )
    else:
        lines.append("_No cross-account holdings overlap detected._")

    lines.extend(["", "## Evidence-Bound Explanation", "", f"**{expl.headline}**", ""])
    for claim in expl.claims:
        refs = ", ".join(claim.evidence_fact_ids)
        lines.append(f"- **[{claim.claim_id}]** {claim.statement} _(Evidence: `{refs}`)_")

    lines.extend(["", "## Explicit Data Gaps & Diagnostics", ""])
    if exp.data_gaps:
        for gap in exp.data_gaps:
            lines.append(
                f"- **[{gap.code.value} / {gap.severity.value}]** `{gap.scope}`: "
                f"{gap.description} _Impact: {gap.impact}_"
            )
    else:
        lines.append("_No data gaps detected._")

    lines.extend(["", f"> {expl.disclaimer}", ""])
    return "\n".join(lines)


def _build_service() -> PortfolioIntelligenceService:
    project_root = Path(__file__).resolve().parents[3]
    settings = Settings.from_env(base_dir=project_root)
    return PortfolioIntelligenceService(
        settings=settings,
        adapter=FixturePortfolioAdapter(settings.fixture_dir),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="portfolio-intel",
        description="Indian Portfolio Intelligence Agent (read-only cross-broker CLI).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_p = sub.add_parser(
        "demo", help="Run offline synthetic demo on baseline + failure scenario."
    )
    demo_p.add_argument("--scenario", default="baseline")
    demo_p.add_argument("--json", action="store_true", dest="as_json")

    analyze_p = sub.add_parser(
        "analyze", help="Analyze a single scenario and print JSON or Markdown."
    )
    analyze_p.add_argument("--scenario", default="baseline")
    analyze_p.add_argument("--format", choices=("markdown", "json"), default="markdown")
    analyze_p.add_argument("--output", type=Path, default=None)

    shock_p = sub.add_parser("shock", help="Run a hypothetical user-defined equity shock.")
    shock_p.add_argument("--scenario", default="baseline")
    shock_p.add_argument("--name", default="Broad -10% Equity Drawdown")
    shock_p.add_argument("--equity-shock-pct", default="-10")

    args = parser.parse_args(argv)
    svc = _build_service()

    if args.command == "demo":
        primary = svc.generate_report(scenario=args.scenario)
        degraded = svc.generate_report(scenario="unavailable_broker")
        if args.as_json:
            print(
                json.dumps(
                    {
                        "primary": primary.model_dump(mode="json"),
                        "failure_scenario_unavailable_broker": degraded.model_dump(mode="json"),
                    },
                    indent=2,
                )
            )
        else:
            print(render_markdown_summary(primary))
            print("\n---\n")
            print(render_markdown_summary(degraded))
        return 0

    if args.command == "analyze":
        report = svc.generate_report(scenario=args.scenario)
        output_text = (
            json.dumps(report.model_dump(mode="json"), indent=2)
            if args.format == "json"
            else render_markdown_summary(report)
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output_text, encoding="utf-8")
        else:
            print(output_text)
        return 0

    if args.command == "shock":
        shock = ScenarioShock(
            name=args.name,
            default_equity_shock_pct=Decimal(args.equity_shock_pct),
        )
        res = svc.run_shock(shock, scenario=args.scenario)
        print(json.dumps(res.model_dump(mode="json"), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
