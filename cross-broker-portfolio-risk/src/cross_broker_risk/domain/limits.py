"""Limit checks.

A limit is ``OK`` only when it is within threshold *and* the data behind it
is complete. If the aggregate is partial, or the metric is unknown, an
unbreached limit is ``INDETERMINATE``: missing positions must never read as
compliance. A breach observed on partial data is still reported as a breach
and flagged as such.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from cross_broker_risk.domain.models import (
    LimitBreach,
    LimitCheck,
    LimitStatus,
    RiskExposure,
    StressResult,
)
from cross_broker_risk.domain.money import ZERO, money


@dataclass(frozen=True)
class LimitSet:
    max_gross_notional: Optional[Decimal] = None
    max_abs_net_delta_exposure: Optional[Decimal] = None
    max_underlying_share: Optional[Decimal] = None
    max_sector_share: Optional[Decimal] = None
    max_stress_loss: Optional[Decimal] = None


def _check(
    limit_id: str,
    metric: str,
    scope: str,
    observed: Optional[Decimal],
    threshold: Decimal,
    data_complete: bool,
) -> LimitCheck:
    if observed is None:
        status = LimitStatus.INDETERMINATE
    elif observed > threshold:
        status = LimitStatus.BREACH
    elif data_complete:
        status = LimitStatus.OK
    else:
        status = LimitStatus.INDETERMINATE
    return LimitCheck(limit_id, metric, scope, observed, threshold, status, not data_complete)


def evaluate_limits(
    limits: LimitSet,
    exposure: RiskExposure,
    stress_results: Sequence[StressResult],
    data_complete: bool,
) -> tuple[LimitCheck, ...]:
    checks: list[LimitCheck] = []

    if limits.max_gross_notional is not None:
        checks.append(
            _check(
                "max_gross_notional",
                "gross_notional",
                "portfolio",
                exposure.gross_notional,
                limits.max_gross_notional,
                data_complete,
            )
        )
    if limits.max_abs_net_delta_exposure is not None:
        checks.append(
            _check(
                "max_abs_net_delta_exposure",
                "abs_net_delta_exposure",
                "portfolio",
                abs(exposure.net_delta_exposure),
                limits.max_abs_net_delta_exposure,
                data_complete,
            )
        )
    if limits.max_underlying_share is not None:
        for underlying in exposure.by_underlying:
            checks.append(
                _check(
                    "max_underlying_share",
                    "share_of_netted_delta",
                    f"underlying:{underlying.key}",
                    underlying.share_of_netted_delta,
                    limits.max_underlying_share,
                    data_complete,
                )
            )
    if limits.max_sector_share is not None:
        for sector in exposure.by_sector:
            checks.append(
                _check(
                    "max_sector_share",
                    "share_of_netted_delta",
                    f"sector:{sector.sector}",
                    sector.share_of_netted_delta,
                    limits.max_sector_share,
                    data_complete,
                )
            )
    if limits.max_stress_loss is not None:
        for result in stress_results:
            checks.append(
                _check(
                    "max_stress_loss",
                    "stress_loss",
                    f"scenario:{result.scenario_id}",
                    money(max(-result.total_pnl, ZERO)),
                    limits.max_stress_loss,
                    data_complete and result.complete,
                )
            )
    return tuple(checks)


def breaches(checks: Sequence[LimitCheck]) -> tuple[LimitBreach, ...]:
    found: list[LimitBreach] = []
    for check in checks:
        if check.status is LimitStatus.BREACH:
            assert check.observed is not None
            found.append(
                LimitBreach(
                    limit_id=check.limit_id,
                    metric=check.metric,
                    scope=check.scope,
                    observed=check.observed,
                    threshold=check.threshold,
                    excess=check.observed - check.threshold,
                    evaluated_on_partial_data=check.evaluated_on_partial_data,
                )
            )
    return tuple(found)
