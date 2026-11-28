"""M5: assemble the machine-readable risk report.

The report is a pure function of its inputs and configuration: it contains
no wall-clock time, so the same inputs always produce byte-identical JSON
and the same ``report_id``. Decimals are serialised as strings.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from cross_broker_risk import __version__
from cross_broker_risk.adapters import contracts as c
from cross_broker_risk.adapters.fixture_provider import RiskInputs
from cross_broker_risk.domain.consolidation import Consolidation
from cross_broker_risk.domain.exposure import sector_of
from cross_broker_risk.domain.historical import METHOD as HISTORICAL_METHOD
from cross_broker_risk.domain.limits import breaches
from cross_broker_risk.domain.models import (
    Bucket,
    CoverageStatus,
    HistoricalRisk,
    HistoricalStatus,
    LimitCheck,
    LimitStatus,
    PriceMark,
    ReportWarning,
    RiskExposure,
    StressResult,
    Valuation,
)
from cross_broker_risk.domain.money import ZERO, money
from cross_broker_risk.domain.options import IST
from cross_broker_risk.errors import ErrorCode

RISK_REPORT_V1 = "cbpr.risk_report.v1"


def _dec(value: Optional[Decimal]) -> Optional[str]:
    return None if value is None else format(value, "f")


def _ts(value: Optional[datetime]) -> Optional[str]:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


def _bucket(bucket: Bucket) -> dict[str, Any]:
    return {
        "long": _dec(bucket.long),
        "short": _dec(bucket.short),
        "gross": _dec(bucket.gross),
        "net": _dec(bucket.net),
        "position_count": bucket.position_count,
    }


def _mark(mark: Optional[PriceMark]) -> Optional[dict[str, Any]]:
    if mark is None:
        return None
    return {
        "instrument_id": mark.instrument_id,
        "status": mark.status.value,
        "price": _dec(mark.price),
        "basis": mark.basis,
        "timestamp_basis": mark.timestamp_basis,
        "age_seconds": mark.age_seconds,
        "unit_uncertainty": _dec(mark.unit_uncertainty),
        "source": mark.source,
        "detail": mark.detail,
    }


def build_warnings(
    consolidation: Consolidation,
    valuations: Sequence[Valuation],
    exposure: RiskExposure,
    historical: HistoricalRisk,
) -> tuple[ReportWarning, ...]:
    warnings: list[ReportWarning] = []

    for coverage in consolidation.coverage:
        scope = f"account:{coverage.account.key}"
        if coverage.status is CoverageStatus.MISSING:
            warnings.append(
                ReportWarning(
                    coverage.reasons[0],
                    scope,
                    f"Account is missing from the aggregate: {coverage.detail}",
                    True,
                )
            )
            continue
        if coverage.status is CoverageStatus.PARTIAL:
            warnings.append(
                ReportWarning(
                    ErrorCode.ACCOUNT_PARTIAL,
                    scope,
                    f"Account is only partly included: {coverage.detail}",
                    True,
                )
            )
        if coverage.snapshot_stale:
            warnings.append(
                ReportWarning(
                    ErrorCode.SNAPSHOT_STALE,
                    scope,
                    f"Positions are {coverage.snapshot_age_seconds}s old at valuation time",
                    False,
                )
            )

    for rejected in consolidation.rejected:
        warnings.append(
            ReportWarning(
                rejected.code,
                f"account:{rejected.account.key}/{rejected.section.value}/{rejected.instrument_id}",
                f"Line rejected and left out of the aggregate: {rejected.detail}",
                True,
            )
        )

    for valuation in valuations:
        scope = f"position:{valuation.position.position_id}"
        if not valuation.valued:
            reasons = ", ".join(code.value for code in valuation.exclusion_reasons)
            warnings.append(
                ReportWarning(
                    valuation.exclusion_reasons[0],
                    scope,
                    f"Position could not be valued and is left out of every total ({reasons})",
                    True,
                )
            )
            continue
        if ErrorCode.PRICE_STALE in valuation.flags:
            warnings.append(
                ReportWarning(
                    ErrorCode.PRICE_STALE,
                    scope,
                    f"Valued with a price that is {valuation.mark.age_seconds}s old",
                    False,
                )
            )
        if ErrorCode.UNDERLYING_PRICE_STALE in valuation.flags:
            assert valuation.underlying_mark is not None
            warnings.append(
                ReportWarning(
                    ErrorCode.UNDERLYING_PRICE_STALE,
                    scope,
                    "Option valued with an underlying price that is "
                    f"{valuation.underlying_mark.age_seconds}s old",
                    False,
                )
            )

    for key in exposure.unclassified_underlyings:
        warnings.append(
            ReportWarning(
                ErrorCode.SECTOR_UNCLASSIFIED,
                f"underlying:{key}",
                "No sector classification; reported under UNCLASSIFIED",
                False,
            )
        )

    if historical.status is HistoricalStatus.UNAVAILABLE and historical.reason is not None:
        warnings.append(
            ReportWarning(
                historical.reason,
                "historical_risk",
                f"Historical risk metrics not produced: {historical.detail}",
                False,
            )
        )

    return tuple(warnings)


def _assumptions(config: c.RiskConfigV1, option_model_id: str) -> list[dict[str, str]]:
    valuation = config.valuation
    return [
        {
            "id": "A1-quantity",
            "text": "qty is shares for cash equities and lots for derivatives; multiplier is "
            "the contract lot size from the instrument master (1 for cash); "
            "notional = qty x multiplier x price.",
        },
        {
            "id": "A2-notional",
            "text": "Cash and futures notional use the instrument's own price. Option notional "
            "uses the underlying spot and is signed by position side, so it is not a "
            "directional measure; use delta exposure for direction. Futures carry no "
            "market value because entry prices are not an input.",
        },
        {
            "id": "A3-netting",
            "text": "Positions net only when economically equivalent: the same ISIN for cash "
            "(across NSE and BSE), or the identical derivative contract. Gross notional is "
            "always the sum of absolute line notionals and is never reduced by netting.",
        },
        {
            "id": "A4-pledged",
            "text": "Pledged shares remain owned and keep full market exposure; they are "
            "reported as a separate position kind. Margin haircuts are not modelled.",
        },
        {
            "id": "A5-prices",
            "text": "Mark is last traded price, else bid-ask mid. A price older than "
            f"{valuation.quote_stale_after_seconds}s is used and flagged stale; a missing price "
            "excludes the position. Uncertainty is half the bid-ask spread per unit and is "
            "unknown without a two-sided quote.",
        },
        {
            "id": "A6-options",
            "text": f"Option model: {option_model_id}. Risk-free rate "
            f"{_dec(valuation.risk_free_rate)} (configured assumption), ACT/365, expiry at "
            f"{valuation.expiry_time_ist.strftime('%H:%M')} IST. Implied volatility is solved "
            "from the option premium and the underlying spot; delta comes from that fit.",
        },
        {
            "id": "A7-stress",
            "text": "Stress shocks are instantaneous and deterministic. Linear positions lose "
            "notional x shock; options are fully revalued at the shocked spot and shifted "
            "volatility. Unvalued positions are excluded and make a scenario incomplete.",
        },
        {"id": "A8-historical", "text": HISTORICAL_METHOD},
        {
            "id": "A9-rounding",
            "text": "Money is INR in exact decimals, quantised to paise with banker's rounding. "
            "Model outputs are quantised (volatility and delta to 6 dp, unit option price to "
            "4 dp) before they are multiplied into money.",
        },
        {
            "id": "A10-data",
            "text": "Fixture mode uses generated, synthetic instruments, prices and positions. "
            "Nothing here is real market or account data, and no result is investment advice.",
        },
    ]


def _report_id(inputs: RiskInputs, config_sha256: str, stress_library_sha256: str) -> str:
    basis = {
        "engine_version": __version__,
        "schema_version": RISK_REPORT_V1,
        "scenario_id": inputs.scenario_id,
        "valuation_time": _ts(inputs.valuation_time),
        "config_sha256": config_sha256,
        "stress_library_sha256": stress_library_sha256,
        "documents": sorted(f"{d.path}:{d.sha256}" for d in inputs.documents),
        "accounts": sorted(a.account.key for a in inputs.accounts),
    }
    digest = hashlib.sha256(json.dumps(basis, sort_keys=True).encode("utf-8")).hexdigest()
    return f"rr-{digest[:16]}"


def build_report(
    *,
    inputs: RiskInputs,
    config: c.RiskConfigV1,
    config_sha256: str,
    stress_library_id: str,
    stress_library_sha256: str,
    option_model_id: str,
    consolidation: Consolidation,
    valuations: Sequence[Valuation],
    exposure: RiskExposure,
    stress: Sequence[StressResult],
    limit_checks: Sequence[LimitCheck],
    historical: HistoricalRisk,
    warnings: Sequence[ReportWarning],
    data_complete: bool,
) -> dict[str, Any]:
    coverage = consolidation.coverage
    stale_positions = [v for v in valuations if v.valued and v.stale]
    price_ages = [
        v.mark.age_seconds for v in valuations if v.valued and v.mark.age_seconds is not None
    ]

    positions = []
    for valuation in valuations:
        position = valuation.position
        underlying_key = position.underlying.economic_key
        positions.append(
            {
                "position_id": position.position_id,
                "broker": position.account.broker,
                "account_alias": position.account.alias,
                "kind": position.kind.value,
                "instrument_id": position.instrument.instrument_id,
                "instrument_type": position.instrument.instrument_type.value,
                "economic_key": position.instrument.economic_key,
                "underlying_key": underlying_key,
                "sector": sector_of(underlying_key, inputs.sectors),
                "qty": _dec(position.qty),
                "multiplier": _dec(position.multiplier),
                "units": _dec(position.units),
                "price": _mark(valuation.mark),
                "underlying_price": _mark(valuation.underlying_mark),
                "notional": _dec(valuation.notional),
                "market_value": _dec(valuation.market_value),
                "delta": _dec(valuation.delta),
                "delta_exposure": _dec(valuation.delta_exposure),
                "implied_vol": _dec(valuation.implied_vol),
                "time_to_expiry_years": _dec(valuation.time_to_expiry_years),
                "value_uncertainty": _dec(valuation.value_uncertainty),
                "valued": valuation.valued,
                "exclusion_reasons": [code.value for code in valuation.exclusion_reasons],
                "flags": [code.value for code in valuation.flags],
                "snapshot_source": position.source,
                "snapshot_as_of": _ts(position.as_of),
            }
        )

    found = breaches(limit_checks)

    return {
        "schema_version": RISK_REPORT_V1,
        "report_id": _report_id(inputs, config_sha256, stress_library_sha256),
        "engine_version": __version__,
        "mode": inputs.mode.value,
        "scenario_id": inputs.scenario_id,
        "base_currency": config.base_currency,
        "valuation_time": _ts(inputs.valuation_time),
        "valuation_time_ist": inputs.valuation_time.astimezone(IST).isoformat(),
        "completeness": {
            "status": "COMPLETE" if data_complete else "PARTIAL",
            "expected_accounts": len(coverage),
            "complete_accounts": sum(c_.status is CoverageStatus.COMPLETE for c_ in coverage),
            "partial_accounts": sum(c_.status is CoverageStatus.PARTIAL for c_ in coverage),
            "missing_accounts": sum(c_.status is CoverageStatus.MISSING for c_ in coverage),
            "rejected_positions": len(consolidation.rejected),
            "unvalued_positions": exposure.excluded_positions,
            "reasons": [
                {"code": w.code.value, "scope": w.scope} for w in warnings if w.affects_completeness
            ],
        },
        "freshness": {
            "quote_stale_after_seconds": config.valuation.quote_stale_after_seconds,
            "snapshot_stale_after_seconds": config.valuation.snapshot_stale_after_seconds,
            "stale_price_positions": len(stale_positions),
            "stale_price_gross_notional": _dec(
                money(sum((abs(v.notional or ZERO) for v in stale_positions), ZERO))
            ),
            "stale_snapshots": sum(c_.snapshot_stale for c_ in coverage),
            "oldest_price_age_seconds": max(price_ages) if price_ages else None,
        },
        "accounts": [
            {
                "broker": c_.account.broker,
                "account_alias": c_.account.alias,
                "status": c_.status.value,
                "reasons": [code.value for code in c_.reasons],
                "detail": c_.detail,
                "sections_included": [s.value for s in c_.sections_included],
                "snapshot_as_of": _ts(c_.snapshot_as_of),
                "snapshot_age_seconds": c_.snapshot_age_seconds,
                "snapshot_stale": c_.snapshot_stale,
                "position_count": c_.position_count,
                "rejected_count": c_.rejected_count,
            }
            for c_ in coverage
        ],
        "positions": positions,
        "rejected_positions": [
            {
                "broker": r.account.broker,
                "account_alias": r.account.alias,
                "section": r.section.value,
                "instrument_id": r.instrument_id,
                "reported_quantity": r.reported_quantity,
                "code": r.code.value,
                "detail": r.detail,
            }
            for r in consolidation.rejected
        ],
        "exposure": {
            "gross_notional": _dec(exposure.gross_notional),
            "net_notional": _dec(exposure.net_notional),
            "gross_notional_after_contract_netting": _dec(
                exposure.gross_notional_after_contract_netting
            ),
            "gross_delta_exposure": _dec(exposure.gross_delta_exposure),
            "net_delta_exposure": _dec(exposure.net_delta_exposure),
            "netted_delta_by_underlying": _dec(exposure.netted_delta_by_underlying),
            "pledged_collateral_value": _dec(exposure.pledged_collateral_value),
            "valuation_uncertainty": {
                "known_amount": _dec(exposure.valuation_uncertainty_known),
                "positions_with_unknown_uncertainty": (
                    exposure.valuation_uncertainty_unknown_positions
                ),
            },
            "valued_positions": exposure.valued_positions,
            "unvalued_positions": exposure.excluded_positions,
            "contract_groups": [
                {
                    "economic_key": g.key,
                    "instrument_type": g.instrument_type.value,
                    "net_units": _dec(g.net_units),
                    "fully_offset": g.fully_offset,
                    "accounts": list(g.accounts),
                    "notional": _bucket(g.notional),
                }
                for g in exposure.contract_groups
            ],
            "by_underlying": [
                {
                    "underlying_key": u.key,
                    "sector": u.sector,
                    "delta_exposure": _bucket(u.delta_exposure),
                    "share_of_netted_delta": _dec(u.share_of_netted_delta),
                }
                for u in exposure.by_underlying
            ],
            "by_sector": [
                {
                    "sector": s.sector,
                    "delta_exposure": _bucket(s.delta_exposure),
                    "abs_net_by_underlying": _dec(s.abs_net_by_underlying),
                    "share_of_netted_delta": _dec(s.share_of_netted_delta),
                }
                for s in exposure.by_sector
            ],
            "notional_by_kind": {b.key: _bucket(b) for b in exposure.by_kind},
            "notional_by_account": {b.key: _bucket(b) for b in exposure.by_account},
        },
        "stress": {
            "library_id": stress_library_id,
            "library_sha256": stress_library_sha256,
            "results": [
                {
                    "scenario_id": r.scenario_id,
                    "version": r.version,
                    "name": r.name,
                    "complete": r.complete,
                    "positions_included": r.positions_included,
                    "positions_excluded": r.positions_excluded,
                    "total_pnl": _dec(r.total_pnl),
                    "linear_pnl": _dec(r.linear_pnl),
                    "option_pnl": _dec(r.option_pnl),
                    "pnl_by_underlying": {k: _dec(v) for k, v in r.by_underlying.items()},
                    "pnl_by_account": {k: _dec(v) for k, v in r.by_account.items()},
                    "pnl_by_position": {k: _dec(v) for k, v in r.position_pnl.items()},
                }
                for r in stress
            ],
        },
        "limits": {
            "summary": {
                status.value: sum(check.status is status for check in limit_checks)
                for status in LimitStatus
            },
            "breaches": [
                {
                    "limit_id": b.limit_id,
                    "metric": b.metric,
                    "scope": b.scope,
                    "observed": _dec(b.observed),
                    "threshold": _dec(b.threshold),
                    "excess": _dec(b.excess),
                    "evaluated_on_partial_data": b.evaluated_on_partial_data,
                }
                for b in found
            ],
            "checks": [
                {
                    "limit_id": check.limit_id,
                    "metric": check.metric,
                    "scope": check.scope,
                    "observed": _dec(check.observed),
                    "threshold": _dec(check.threshold),
                    "status": check.status.value,
                    "evaluated_on_partial_data": check.evaluated_on_partial_data,
                }
                for check in limit_checks
            ],
        },
        "historical_risk": {
            "status": historical.status.value,
            "reason": historical.reason.value if historical.reason else None,
            "detail": historical.detail,
            "method": historical.method,
            "observations": historical.observations,
            "window_start": historical.window_start.isoformat()
            if historical.window_start
            else None,
            "window_end": historical.window_end.isoformat() if historical.window_end else None,
            "dates_dropped_in_alignment": historical.dates_dropped_in_alignment,
            "daily_volatility": _dec(historical.daily_volatility),
            "annualised_volatility": _dec(historical.annualised_volatility),
            "tail_metrics": [
                {
                    "confidence": _dec(t.confidence),
                    "tail_observations": t.tail_observations,
                    "value_at_risk": _dec(t.var),
                    "expected_shortfall": _dec(t.expected_shortfall),
                }
                for t in historical.tail_metrics
            ],
            "underlyings": list(historical.underlyings),
            "based_on_partial_data": historical.based_on_partial_data,
        },
        "warnings": [
            {
                "code": w.code.value,
                "scope": w.scope,
                "message": w.message,
                "affects_completeness": w.affects_completeness,
            }
            for w in warnings
        ],
        "inputs": [
            {
                "kind": d.kind,
                "path": d.path,
                "schema_version": d.schema_version,
                "source": d.source,
                "effective": d.effective,
                "ingested_at": _ts(d.ingested_at),
                "sha256": d.sha256,
            }
            for d in inputs.documents
        ],
        "config": {"config_id": config.config_id, "sha256": config_sha256},
        "assumptions": _assumptions(config, option_model_id),
    }
