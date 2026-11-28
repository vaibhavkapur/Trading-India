"""Long-only constrained portfolio construction with turnover control (milestone M3).

Steps, all deterministic:

1. **Select** up to ``top_n`` ranked instruments. Current holdings ranked within
   ``buffer_rank`` are retained first (hysteresis); remaining slots go to the best-ranked
   non-holdings.
2. **Target weights** proportional to a preference (linear in rank, or equal), subject to a
   per-name cap and a per-sector cap. Capping is two-level water-filling: sector budgets are
   split under sector capacities, then each sector's budget is split under name caps. Excess
   is always redistributed in proportion to preference among uncapped items.
3. **Turnover control**. First *cure*: if drift has pushed current weights over a cap, clip
   them back with the same water-filling (preference = current weights), which is the
   smallest proportional adjustment that restores the caps. Then *blend*: move a fraction
   ``lambda`` of the way from the cured portfolio to the target, choosing the largest
   ``lambda`` whose one-way turnover from the current portfolio stays within the cap. Both
   endpoints satisfy the caps, so every blend does too. Hard caps outrank the turnover cap:
   if the cure alone needs more turnover than allowed, the least-turnover blend is used and
   the breach is recorded as ``turnover_cap_relaxed``. The blend aims under the cap by the
   most that integer rounding can add (half a ppm per instrument), so the rounded weights
   honour the cap too. A cap of 100% disables the control.
4. **Round** to integer parts-per-million by largest remainder without crossing a cap, so
   weights plus cash sum to exactly 1,000,000.

One-way turnover is half the sum of absolute weight changes across instruments. The initial
funding from cash is exempt from the turnover cap.

Holdings with no price at decision time cannot be traded: they are frozen at their current
weight, excluded from selection, and listed as cap-exempt if they sit above a cap.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, FrozenSet, List, Tuple

import numpy as np
import polars as pl

from factor_engine.config import PortfolioConfig
from factor_engine.domain.contracts import PortfolioWeights, UniverseSnapshot
from factor_engine.domain.money import PPM, stable_id
from factor_engine.domain.timeutil import iso_utc
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.ranking import RankingResult

_TOL = 1e-12
_BISECTION_STEPS = 60


@dataclass(frozen=True)
class PriorHoldings:
    """Portfolio just before the rebalance, as fractions of NAV at decision-time prices."""

    weights: Dict[str, float] = field(default_factory=dict)
    cash: float = 1.0
    frozen: FrozenSet[str] = frozenset()
    sectors: Dict[str, str] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.weights


def waterfill(preference: np.ndarray, caps: np.ndarray, budget: float) -> np.ndarray:
    """Split ``budget`` in proportion to ``preference`` without exceeding any item's cap."""
    allocation = np.zeros(len(preference))
    if budget <= 0.0 or len(preference) == 0:
        return allocation
    if caps.sum() < budget - 1e-9:
        raise EngineError(
            ErrorCode.INFEASIBLE_CONSTRAINTS,
            "caps cannot absorb the budget",
            {"budget": budget, "total_capacity": float(caps.sum())},
        )
    free = caps > 0.0
    remaining = budget
    while free.any() and remaining > 0.0:
        pref = preference[free].astype(float)
        total = pref.sum()
        share = remaining * (pref / total if total > 0.0 else np.full(pref.shape, 1.0 / pref.size))
        over = share > caps[free] + 1e-15
        if not over.any():
            allocation[free] = share
            break
        capped = np.flatnonzero(free)[over]
        allocation[capped] = caps[capped]
        remaining -= float(caps[capped].sum())
        free[capped] = False
    return allocation


def capped_allocation(
    preference: Dict[str, float],
    sectors: Dict[str, str],
    name_cap: float,
    sector_cap: float,
    budget: float,
    frozen_by_sector: Dict[str, float],
) -> Tuple[Dict[str, float], float]:
    """Allocate ``budget`` across ``preference`` under name and sector caps.

    Returns ``(weights, unallocated)``. ``unallocated`` is positive only when the caps cannot
    hold the whole budget; the caller decides whether that is an error or cash.
    """
    sector_names = sorted({sectors[i] for i in preference})
    by_sector = {s: sorted(i for i in preference if sectors[i] == s) for s in sector_names}
    capacity = np.array(
        [
            min(max(sector_cap - frozen_by_sector.get(s, 0.0), 0.0), len(by_sector[s]) * name_cap)
            for s in sector_names
        ]
    )
    placeable = min(budget, float(capacity.sum()))
    demand = np.array([sum(preference[i] for i in by_sector[s]) for s in sector_names])
    sector_budget = waterfill(demand, capacity, placeable)
    weights: Dict[str, float] = {}
    for sector, allotted in zip(sector_names, sector_budget):
        names = by_sector[sector]
        split = waterfill(
            np.array([preference[i] for i in names]),
            np.full(len(names), name_cap),
            min(float(allotted), len(names) * name_cap),
        )
        weights.update({inst: float(w) for inst, w in zip(names, split)})
    return weights, max(budget - placeable, 0.0)


def _select(
    ranked_ids: List[str], rank: Dict[str, int], held: FrozenSet[str], cfg: PortfolioConfig
) -> Tuple[List[str], int]:
    retained = [i for i in ranked_ids if i in held and rank[i] <= cfg.buffer_rank][: cfg.top_n]
    retained_set = set(retained)
    entrants = [i for i in ranked_ids if i not in retained_set][: cfg.top_n - len(retained)]
    return sorted(retained + entrants, key=lambda i: rank[i]), len(retained)


def round_to_ppm(
    weights: Dict[str, float],
    cash: float,
    fixed_ppm: Dict[str, int],
    sectors: Dict[str, str],
    name_cap_ppm: int,
    sector_cap_ppm: int,
    exempt_sectors: FrozenSet[str],
) -> Tuple[Dict[str, int], int]:
    """Largest-remainder rounding to integer ppm that never crosses a name or sector cap.

    ``fixed_ppm`` holds frozen positions, which are passed through untouched. Whatever cannot
    be placed on an instrument without breaching a cap goes to cash.
    """
    result: Dict[str, int] = {}
    fraction: Dict[str, float] = {}
    sector_used: Dict[str, int] = {}
    for instrument, ppm in fixed_ppm.items():
        sector_used[sectors[instrument]] = sector_used.get(sectors[instrument], 0) + ppm
    for instrument, weight in weights.items():
        exact = weight * PPM
        floor = min(math.floor(exact + 1e-6), name_cap_ppm)
        result[instrument] = floor
        fraction[instrument] = exact - floor
        sector_used[sectors[instrument]] = sector_used.get(sectors[instrument], 0) + floor
    cash_ppm = math.floor(cash * PPM + 1e-6)
    remainder = PPM - sum(fixed_ppm.values()) - sum(result.values()) - cash_ppm
    if remainder < 0:  # only reachable through the 1e-6 guard above; give it back from cash
        cash_ppm += remainder
        remainder = 0
        if cash_ppm < 0:
            raise EngineError(ErrorCode.INVALID_INPUT, "weights passed to rounding exceed 100%")

    order = sorted(result, key=lambda i: (-fraction[i], i))
    while remainder > 0:
        placed = False
        for instrument in order:
            if remainder == 0:
                break
            sector = sectors[instrument]
            sector_ok = sector in exempt_sectors or sector_used[sector] < sector_cap_ppm
            if result[instrument] < name_cap_ppm and sector_ok:
                result[instrument] += 1
                sector_used[sector] += 1
                remainder -= 1
                placed = True
        if not placed:
            break
    cash_ppm += remainder
    return {i: w for i, w in result.items() if w > 0}, cash_ppm


def _breaches_caps(
    weights: Dict[str, float],
    sectors: Dict[str, str],
    name_cap: float,
    sector_cap: float,
    frozen_by_sector: Dict[str, float],
) -> bool:
    totals = dict(frozen_by_sector)
    for instrument, weight in weights.items():
        if weight > name_cap + _TOL:
            return True
        totals[sectors[instrument]] = totals.get(sectors[instrument], 0.0) + weight
    return any(
        total > sector_cap + _TOL and total > frozen_by_sector.get(sector, 0.0) + _TOL
        for sector, total in totals.items()
    )


def _blend_fraction(
    current: Dict[str, float],
    start: Dict[str, float],
    desired: Dict[str, float],
    turnover_cap: float,
) -> Tuple[float, bool]:
    """Largest ``lambda`` in [0, 1] such that moving from ``current`` to
    ``start + lambda * (desired - start)`` costs at most ``turnover_cap`` one-way.

    Turnover is convex and piecewise linear in ``lambda``. If even its minimum exceeds the
    cap, the minimiser is returned with ``relaxed=True``.
    """
    ids = sorted(current)

    def turnover(lam: float) -> float:
        return 0.5 * sum(abs(start[i] + lam * (desired[i] - start[i]) - current[i]) for i in ids)

    if turnover(1.0) <= turnover_cap + _TOL:
        return 1.0, False
    # The minimum of a convex piecewise-linear function sits at an endpoint or a kink.
    kinks = [0.0]
    for i in ids:
        step = desired[i] - start[i]
        if abs(step) > _TOL:
            kink = (current[i] - start[i]) / step
            if 0.0 < kink < 1.0:
                kinks.append(kink)
    low = min(kinks, key=lambda lam: (turnover(lam), -lam))
    if turnover(low) > turnover_cap + _TOL:
        return low, True
    high = 1.0
    for _ in range(_BISECTION_STEPS):
        mid = (low + high) / 2.0
        if turnover(mid) <= turnover_cap:
            low = mid
        else:
            high = mid
    return low, False


def construct_portfolio(
    *,
    ranking: RankingResult,
    universe: UniverseSnapshot,
    prior: PriorHoldings,
    cfg: PortfolioConfig,
    as_of: datetime,
) -> PortfolioWeights:
    name_cap = cfg.name_cap_ppm / PPM
    sector_cap = cfg.sector_cap_ppm / PPM
    turnover_cap = cfg.turnover_cap_ppm / PPM

    ranked_frame = ranking.frame.filter(pl.col("rank").is_not_null()).sort("rank")
    ranked_ids: List[str] = ranked_frame["instrument_id"].to_list()
    rank = dict(zip(ranked_ids, ranked_frame["rank"].to_list()))
    sectors: Dict[str, str] = {**prior.sectors, **universe.sectors}

    held = frozenset(i for i, w in prior.weights.items() if w > 0.0)
    missing_sector = sorted(i for i in held if i not in sectors)
    if missing_sector:
        raise EngineError(
            ErrorCode.INVALID_INPUT, "held instruments without a sector", {"ids": missing_sector}
        )
    frozen = held & prior.frozen
    tradable_held = held - frozen
    frozen_by_sector: Dict[str, float] = {}
    for instrument in sorted(frozen):
        sector = sectors[instrument]
        frozen_by_sector[sector] = frozen_by_sector.get(sector, 0.0) + prior.weights[instrument]
    budget = 1.0 - sum(frozen_by_sector.values())

    # --- selection and target ------------------------------------------------------------------
    selectable = [i for i in ranked_ids if i not in frozen]
    if not selectable:
        raise EngineError(
            ErrorCode.INFEASIBLE_CONSTRAINTS,
            "no ranked, tradable instruments to build a portfolio from",
            {"universe_members": len(universe.members)},
        )
    selected, retained = _select(selectable, rank, tradable_held, cfg)
    count = len(selected)
    if cfg.weighting == "rank_linear":
        preference = {inst: float(count - pos) for pos, inst in enumerate(selected)}
    else:
        preference = {inst: 1.0 for inst in selected}
    target, unallocated = capped_allocation(
        preference, sectors, name_cap, sector_cap, budget, frozen_by_sector
    )
    if unallocated > 1e-9:
        per_sector: Dict[str, int] = {}
        for inst in selected:
            per_sector[sectors[inst]] = per_sector.get(sectors[inst], 0) + 1
        raise EngineError(
            ErrorCode.INFEASIBLE_CONSTRAINTS,
            "name and sector caps cannot hold a fully invested portfolio of the selected names",
            {
                "selected": count,
                "unallocated_weight": unallocated,
                "name_cap": cfg.name_cap,
                "sector_cap": cfg.sector_cap,
                "names_per_sector": dict(sorted(per_sector.items())),
            },
        )

    # --- turnover control ----------------------------------------------------------------------
    ids = sorted(set(target) | tradable_held)
    current = {i: prior.weights.get(i, 0.0) for i in ids}
    desired = {i: target.get(i, 0.0) for i in ids}
    target_turnover = 0.5 * sum(abs(desired[i] - current[i]) for i in ids)

    start, start_cash = dict(current), prior.cash
    held_now = {i: w for i, w in current.items() if w > 0.0}
    cured = _breaches_caps(held_now, sectors, name_cap, sector_cap, frozen_by_sector)
    if cured:
        cured_weights, to_cash = capped_allocation(
            held_now, sectors, name_cap, sector_cap, sum(held_now.values()), frozen_by_sector
        )
        start = {i: cured_weights.get(i, 0.0) for i in ids}
        start_cash = prior.cash + to_cash
    cure_turnover = 0.5 * sum(abs(start[i] - current[i]) for i in ids)

    if prior.is_empty or cfg.turnover_cap_ppm >= PPM:
        lam, relaxed = 1.0, False
    else:
        # Rounding to ppm moves each weight by less than 1 ppm, so it can add at most this
        # much one-way turnover. Aim under the cap by that margin so the rounded portfolio
        # still honours it.
        rounding_margin = 0.5 * len(ids) / PPM
        lam, relaxed = _blend_fraction(
            current, start, desired, max(turnover_cap - rounding_margin, 0.0)
        )
    blended = {i: start[i] + lam * (desired[i] - start[i]) for i in ids}
    blended = {i: w for i, w in blended.items() if w > _TOL}
    cash = start_cash * (1.0 - lam)

    # --- integer weights -------------------------------------------------------------------------
    fixed_ppm = {i: max(1, round(prior.weights[i] * PPM)) for i in sorted(frozen)}
    exempt_sectors = frozenset(s for s, w in frozen_by_sector.items() if w > sector_cap - _TOL)
    weights_ppm, cash_ppm = round_to_ppm(
        blended, cash, fixed_ppm, sectors, cfg.name_cap_ppm, cfg.sector_cap_ppm, exempt_sectors
    )
    planned_turnover = 0.5 * sum(abs(weights_ppm.get(i, 0) / PPM - current[i]) for i in ids)
    weights_ppm.update(fixed_ppm)

    target_sector: Dict[str, float] = {}
    for instrument, weight in target.items():
        target_sector[sectors[instrument]] = target_sector.get(sectors[instrument], 0.0) + weight
    diagnostics: Dict[str, Any] = {
        "selected": count,
        "retained_by_buffer": retained,
        "entrants": count - retained,
        "initial_funding": prior.is_empty,
        "uncapped_max_name_weight": max(preference.values()) / sum(preference.values()),
        "target_max_name_weight": max(target.values()),
        "target_max_sector_weight": max(target_sector.values()),
        "names_at_cap": sorted(i for i, w in target.items() if w >= name_cap - 1e-9),
        "sectors_at_cap": sorted(
            s
            for s, w in target_sector.items()
            if w + frozen_by_sector.get(s, 0.0) >= sector_cap - 1e-9
        ),
        "target_turnover": target_turnover,
        "cap_cure_applied": cured,
        "cap_cure_turnover": cure_turnover,
        "planned_turnover": planned_turnover,
        "turnover_cap": turnover_cap,
        "turnover_lambda": lam,
        "turnover_cap_binding": lam < 1.0,
        "turnover_cap_relaxed": relaxed,
        "frozen": sorted(frozen),
    }

    portfolio_id = stable_id(
        "pf",
        universe.snapshot_id,
        iso_utc(as_of),
        json.dumps(sorted(weights_ppm.items())),
        cash_ppm,
        cfg.name_cap,
        cfg.sector_cap,
        cfg.turnover_cap,
    )
    return PortfolioWeights(
        portfolio_id=portfolio_id,
        as_of=as_of,
        universe_snapshot_id=universe.snapshot_id,
        weights_ppm=dict(sorted(weights_ppm.items())),
        cash_ppm=cash_ppm,
        sectors={i: sectors[i] for i in sorted(weights_ppm)},
        name_cap_ppm=cfg.name_cap_ppm,
        sector_cap_ppm=cfg.sector_cap_ppm,
        cap_exempt_instruments=tuple(sorted(frozen)),
        cap_exempt_sectors=tuple(sorted(exempt_sectors)),
        diagnostics=diagnostics,
    ).validate()
