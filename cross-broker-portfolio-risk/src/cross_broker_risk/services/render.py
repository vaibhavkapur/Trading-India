"""Plain-text rendering of a risk report for the terminal demo."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional


def format_inr(amount: Optional[str]) -> str:
    """Format with Indian digit grouping, e.g. 11615150.00 -> ₹1,16,15,150.00."""
    if amount is None:
        return "unknown"
    value = Decimal(amount)
    whole, fraction = f"{abs(value):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join([*groups, tail])
    return f"{'-' if value < 0 else ''}₹{whole}.{fraction}"


def _pct(share: Optional[str]) -> str:
    return "n/a" if share is None else f"{Decimal(share) * 100:.2f}%"


def _rule(title: str) -> list[str]:
    return ["", title, "-" * len(title)]


def render_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    completeness = report["completeness"]
    exposure = report["exposure"]

    lines.append(f"Scenario '{report['scenario_id']}'  report {report['report_id']}")
    lines.append(
        f"Valuation time {report['valuation_time_ist']} IST  "
        f"mode={report['mode']}  completeness={completeness['status']}"
    )

    lines += _rule("M1  Consolidated accounts and positions")
    for account in report["accounts"]:
        note = f"  ({account['detail']})" if account["detail"] else ""
        lines.append(
            f"  {account['broker']:<8} {account['account_alias']:<8} {account['status']:<9}"
            f" positions={account['position_count']} rejected={account['rejected_count']}{note}"
        )
    kinds = exposure["notional_by_kind"]
    for kind in sorted(kinds):
        lines.append(
            f"  {kind:<19} lines={kinds[kind]['position_count']:<2} "
            f"gross notional {format_inr(kinds[kind]['gross'])}"
        )
    for rejected in report["rejected_positions"]:
        lines.append(
            f"  REJECTED {rejected['broker']} {rejected['instrument_id']} "
            f"[{rejected['code']}] {rejected['detail']}"
        )

    lines += _rule("M2  Prices, multipliers, freshness")
    lines.append(
        f"  {'position':<58} {'qty':>5} {'mult':>5} {'price':>10} {'status':<8} {'notional':>17}"
    )
    for position in report["positions"]:
        price = position["price"]
        lines.append(
            f"  {position['position_id']:<58} {position['qty']:>5} {position['multiplier']:>5} "
            f"{price['price'] or '-':>10} {price['status']:<8} "
            f"{format_inr(position['notional']):>17}"
        )
    freshness = report["freshness"]
    uncertainty = exposure["valuation_uncertainty"]
    lines.append(
        f"  stale-priced positions: {freshness['stale_price_positions']} "
        f"(gross {format_inr(freshness['stale_price_gross_notional'])}); "
        f"unvalued: {exposure['unvalued_positions']}"
    )
    lines.append(
        f"  bid-ask valuation uncertainty: {format_inr(uncertainty['known_amount'])} known, "
        f"{uncertainty['positions_with_unknown_uncertainty']} position(s) unknown"
    )

    lines += _rule("M3  Exposure, concentration, deterministic shocks")
    for label, field in (
        ("gross notional", "gross_notional"),
        ("gross after netting equivalent contracts", "gross_notional_after_contract_netting"),
        ("net notional", "net_notional"),
        ("net delta exposure", "net_delta_exposure"),
        ("pledged collateral value", "pledged_collateral_value"),
    ):
        lines.append(f"  {label:<42} {format_inr(exposure[field]):>17}")
    for group in exposure["contract_groups"]:
        if group["fully_offset"]:
            lines.append(
                f"  fully offset across {', '.join(group['accounts'])}: {group['economic_key']} "
                f"(gross {format_inr(group['notional']['gross'])} retained)"
            )
    lines.append("  net delta exposure by sector (share of netted delta):")
    for sector in exposure["by_sector"]:
        lines.append(
            f"    {sector['sector']:<13} {format_inr(sector['delta_exposure']['net']):>16}  "
            f"{_pct(sector['share_of_netted_delta']):>7}"
        )
    lines.append("  stress scenarios:")
    for result in report["stress"]["results"]:
        flag = "" if result["complete"] else "  INCOMPLETE"
        lines.append(
            f"    {result['scenario_id']:<26} {format_inr(result['total_pnl']):>16}  "
            f"(linear {format_inr(result['linear_pnl'])}, options "
            f"{format_inr(result['option_pnl'])}){flag}"
        )
    summary = report["limits"]["summary"]
    lines.append(
        f"  limits: {summary['OK']} ok, {summary['BREACH']} breach, "
        f"{summary['INDETERMINATE']} indeterminate"
    )
    for breach in report["limits"]["breaches"]:
        lines.append(
            f"    BREACH {breach['limit_id']} {breach['scope']}: "
            f"{breach['observed']} > {breach['threshold']}"
        )

    lines += _rule("M4  Historical risk (optional)")
    historical = report["historical_risk"]
    if historical["status"] == "COMPUTED":
        lines.append(
            f"  {historical['observations']} daily returns "
            f"{historical['window_start']}..{historical['window_end']}; "
            f"daily vol {format_inr(historical['daily_volatility'])}"
        )
        for tail in historical["tail_metrics"]:
            lines.append(
                f"  {_pct(tail['confidence'])} 1-day VaR {format_inr(tail['value_at_risk'])}  "
                f"ES {format_inr(tail['expected_shortfall'])}"
            )
        if historical["based_on_partial_data"]:
            lines.append("  NOTE: computed on a partial aggregate")
    else:
        lines.append(f"  {historical['status']}: {historical['detail']}")

    lines += _rule("M5  Warnings")
    if not report["warnings"]:
        lines.append("  none")
    for warning in report["warnings"]:
        marker = "!" if warning["affects_completeness"] else "-"
        lines.append(f"  {marker} [{warning['code']}] {warning['scope']}: {warning['message']}")

    return "\n".join(lines)
