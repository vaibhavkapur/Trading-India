"""M5: Privacy-preserving synthetic evaluation suite."""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from portfolio_intel.adapters.fixture_provider import FixturePortfolioAdapter
from portfolio_intel.config import Settings
from portfolio_intel.errors import ErrorCode
from portfolio_intel.services.portfolio_service import PortfolioIntelligenceService

PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
TOKEN_RE = re.compile(r"Bearer\s+(?!\[REDACTED\])[A-Za-z0-9._\-]{8,}", re.IGNORECASE)


def run_evaluation(project_root: Path) -> dict[str, Any]:
    settings = Settings.from_env(base_dir=project_root)
    svc = PortfolioIntelligenceService(
        settings=settings,
        adapter=FixturePortfolioAdapter(settings.fixture_dir),
    )

    scenarios = ("baseline", "unavailable_broker", "duplicate_ids", "missing_cost_basis")
    expected_gap_codes = {
        "baseline": set(),
        "unavailable_broker": {ErrorCode.BROKER_UNAVAILABLE.value},
        "duplicate_ids": {ErrorCode.DUPLICATE_HOLDING_ID.value},
        "missing_cost_basis": {ErrorCode.MISSING_COST_BASIS.value, ErrorCode.STALE_QUOTE.value},
    }

    total_claims = 0
    grounded_claims = 0
    expected_gaps_total = 0
    recalled_gaps_total = 0
    privacy_leaks = 0
    polars_mismatches = 0
    deterministic_matches = 0

    per_scenario: dict[str, Any] = {}

    for sc in scenarios:
        rep1 = svc.generate_report(scenario=sc)
        rep2 = svc.generate_report(scenario=sc)

        # 1. Determinism check across reruns
        same_totals = (
            rep1.exposure.total_equity_holdings_inr == rep2.exposure.total_equity_holdings_inr
            and rep1.exposure.total_available_cash_inr == rep2.exposure.total_available_cash_inr
            and rep1.exposure.pnl_summary == rep2.exposure.pnl_summary
            and rep1.explanation.claims == rep2.explanation.claims
        )
        if same_totals:
            deterministic_matches += 1

        # 2. Evidence grounding check
        fact_ids = {f.fact_id for f in rep1.explanation.evidence_facts}
        for clm in rep1.explanation.claims:
            total_claims += 1
            if (
                rep1.explanation.grounded_verified
                and clm.evidence_fact_ids
                and all(fid in fact_ids for fid in clm.evidence_fact_ids)
            ):
                grounded_claims += 1

        # 3. Data-gap recall check
        observed_codes = {g.code.value for g in rep1.explanation.data_gaps}
        req_codes = expected_gap_codes[sc]
        expected_gaps_total += len(req_codes)
        recalled_gaps_total += len(req_codes & observed_codes)

        # 4. Polars cross-check vs exact Decimal sector sum
        polars_sum = sum(
            Decimal(str(row["total_value_inr"])) for row in rep1.exposure.polars_sector_summary
        )
        if abs(polars_sum - rep1.exposure.total_equity_holdings_inr) > Decimal("0.01"):
            polars_mismatches += 1

        # 5. Privacy check on serialized report & logs
        serialized = json.dumps(rep1.model_dump(mode="json"))
        if PAN_RE.search(serialized) or TOKEN_RE.search(serialized):
            privacy_leaks += 1

        per_scenario[sc] = {
            "deterministic_rerun": same_totals,
            "grounded_verified": rep1.explanation.grounded_verified,
            "claim_count": len(rep1.explanation.claims),
            "expected_gap_codes": sorted(req_codes),
            "observed_gap_codes": sorted(observed_codes),
            "gap_recall_complete": req_codes.issubset(observed_codes),
        }

    grounding_rate = round(grounded_claims / total_claims, 4) if total_claims else 0.0
    gap_recall = round(recalled_gaps_total / expected_gaps_total, 4) if expected_gaps_total else 1.0
    passed = (
        grounding_rate == 1.0
        and gap_recall == 1.0
        and privacy_leaks == 0
        and polars_mismatches == 0
        and deterministic_matches == len(scenarios)
    )

    return {
        "schema_version": "pia.evaluation_report.v1",
        "evaluated_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "passed": passed,
        "summary": {
            "scenarios_evaluated": len(scenarios),
            "deterministic_matches": deterministic_matches,
            "claim_grounding_rate": grounding_rate,
            "total_claims": total_claims,
            "data_gap_recall": gap_recall,
            "polars_decimal_mismatches": polars_mismatches,
            "privacy_leaks_detected": privacy_leaks,
        },
        "per_scenario": per_scenario,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run M5 synthetic evaluation suite.")
    parser.add_argument("--output", type=Path, default=Path("reports/evaluation_report.json"))
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parents[1]
    result = run_evaluation(project_root)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")

    if not result["passed"]:
        print("FAIL: Evaluation suite detected regressions.")
        return 1
    print(
        f"OK: Evaluation passed (grounding={result['summary']['claim_grounding_rate']}, "
        f"gap_recall={result['summary']['data_gap_recall']}, "
        f"privacy_leaks={result['summary']['privacy_leaks_detected']}) -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
