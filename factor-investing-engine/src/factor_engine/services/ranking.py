"""Winsorisation, missing-value treatment and sector-aware ranking (milestone M2).

Order of operations, per decision date and across universe members only:

1. Winsorise each descriptor: the configured share of values in each tail is replaced by
   the nearest value inside the tail (bounds are observed values, not interpolated ones).
2. Standardise it within sector (z-score, ddof=1). A sector with too few values, or with no
   dispersion, falls back to the universe-wide z-score for that descriptor.
3. Average the descriptor z-scores available in each factor group, then re-standardise the
   group score across the universe so groups with more descriptors do not carry less weight.
4. Composite = weighted mean of group scores. Missing-value policy: an instrument needs at
   least ``min_factors_present`` group scores; any still-missing group is imputed at 0.0 (the
   neutral score) and recorded in ``imputed_groups``. Below the minimum the composite stays
   null and the instrument is unranked.
5. Rank by composite, descending. Composites equal to 12 decimal places are treated as tied
   and ordered by instrument ID, so floating-point noise cannot reorder a genuine tie.

Every step is unchanged by a positive rescaling of a descriptor's units (and, for the log
size descriptor, by the additive shift a unit change produces).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import polars as pl

from factor_engine.config import FactorConfig, RankingConfig
from factor_engine.domain import factor_definitions as fd
from factor_engine.domain.contracts import STATUS_OK, FactorObservationSet, UniverseSnapshot

REASON_INSUFFICIENT_COVERAGE = "INSUFFICIENT_FACTOR_COVERAGE"
SCOPE_SECTOR = "sector"
SCOPE_UNIVERSE = "universe"
TIE_DECIMALS = 12
_NOISE = 1e-12
# floor(0.1 * 10) must be 1 even though 0.1 * 10 can land a hair under 1 in binary floats.
_COUNT_EPS = 1e-9


@dataclass(frozen=True)
class RankingResult:
    as_of: datetime
    universe_snapshot_id: str
    frame: pl.DataFrame
    diagnostics: Dict[str, Any]

    def ranked_ids(self) -> List[str]:
        """Instrument IDs in rank order (best first); unranked instruments are omitted."""
        return (
            self.frame.filter(pl.col("rank").is_not_null()).sort("rank")["instrument_id"].to_list()
        )


def winsorize(
    values: np.ndarray, lower_q: float, upper_q: float
) -> Tuple[np.ndarray, Optional[Tuple[float, float]]]:
    """Replace the tails of the non-missing values with the nearest value inside them.

    With ``n`` non-missing values, the ``floor(lower_q * n)`` smallest are raised to the next
    value up and the ``floor((1 - upper_q) * n)`` largest are lowered to the next value down.
    The bounds are therefore always observed values, so one extreme point cannot drag a bound
    toward itself the way an interpolated percentile would. Fewer than ``1 / tail`` values
    means nothing is clipped. Returns the clipped copy and the bounds (``None`` if unclipped).
    """
    present = ~np.isnan(values)
    n = int(present.sum())
    drop_low = int(np.floor(lower_q * n + _COUNT_EPS))
    drop_high = int(np.floor((1.0 - upper_q) * n + _COUNT_EPS))
    if n < 2 or (drop_low == 0 and drop_high == 0):
        return values.copy(), None
    ordered = np.sort(values[present])
    low = ordered[min(drop_low, n - 1)]
    high = ordered[max(n - 1 - drop_high, 0)]
    if low > high:  # the tails overlap: everything collapses to the middle
        low = high = ordered[n // 2]
    return np.clip(values, low, high), (float(low), float(high))


def has_dispersion(observed: np.ndarray) -> bool:
    """Whether non-missing values differ by more than floating-point noise.

    Winsorising can leave a group holding one value plus copies of a clipping bound that
    differs from it only in the last bits. Standardising that would turn rounding noise into
    z-scores of order one, so a spread below ``_NOISE`` of the values' magnitude counts as none.
    """
    if observed.size < 2:
        return False
    return float(np.ptp(observed)) > _NOISE * float(np.abs(observed).max())


def zscore(values: np.ndarray) -> np.ndarray:
    """(x - mean) / stdev(ddof=1) over non-missing values; all zeros when there is no dispersion."""
    out = np.full(values.shape, np.nan)
    present = ~np.isnan(values)
    observed = values[present]
    if observed.size == 0:
        return out
    if not has_dispersion(observed):
        out[present] = 0.0
        return out
    out[present] = (observed - observed.mean()) / observed.std(ddof=1)
    return out


def neutral_zscore(
    values: np.ndarray, sectors: np.ndarray, mode: str, min_sector_size: int
) -> Tuple[np.ndarray, Dict[str, str]]:
    """Sector-relative z-scores with a documented universe-wide fallback per sector."""
    universe_wide = zscore(values)
    if mode == SCOPE_UNIVERSE:
        return universe_wide, {}
    out = np.full(values.shape, np.nan)
    scopes: Dict[str, str] = {}
    for sector in sorted(set(sectors.tolist())):
        members = sectors == sector
        observed = values[members][~np.isnan(values[members])]
        if observed.size >= min_sector_size and has_dispersion(observed):
            out[members] = zscore(values[members])
            scopes[sector] = SCOPE_SECTOR
        else:
            out[members] = universe_wide[members]
            scopes[sector] = SCOPE_UNIVERSE
    return out, scopes


def rank_universe(
    observations: FactorObservationSet,
    universe: UniverseSnapshot,
    ranking: RankingConfig,
    factors: FactorConfig,
) -> RankingResult:
    members = list(universe.members)
    sectors = np.array([universe.sectors[m] for m in members], dtype=object)
    position = {m: i for i, m in enumerate(members)}
    n = len(members)

    raw: Dict[str, np.ndarray] = {fid: np.full(n, np.nan) for fid in fd.FACTOR_IDS}
    ok_rows = observations.frame.filter(pl.col("status") == STATUS_OK)
    for instrument, factor_id, value in ok_rows.select(
        "instrument_id", "factor_id", "value"
    ).iter_rows():
        if instrument in position:
            raw[factor_id][position[instrument]] = value

    columns: Dict[str, Any] = {"instrument_id": members, "sector": sectors.tolist()}
    diagnostics: Dict[str, Any] = {"winsor_bounds": {}, "zscore_scope": {}, "missing": {}}
    z: Dict[str, np.ndarray] = {}
    for factor_id in fd.FACTOR_IDS:
        clipped, bounds = winsorize(
            raw[factor_id], ranking.winsor_lower_quantile, ranking.winsor_upper_quantile
        )
        z[factor_id], scopes = neutral_zscore(
            clipped, sectors, ranking.neutralization, ranking.min_sector_size
        )
        columns[f"raw__{factor_id}"] = _nullable(raw[factor_id])
        columns[f"z__{factor_id}"] = _nullable(z[factor_id])
        diagnostics["winsor_bounds"][factor_id] = list(bounds) if bounds else None
        diagnostics["zscore_scope"][factor_id] = scopes
        diagnostics["missing"][factor_id] = int(np.isnan(raw[factor_id]).sum())

    total_weight = sum(factors.group_weights.values())
    composite = np.zeros(n)
    present_count = np.zeros(n, dtype=int)
    imputed: List[List[str]] = [[] for _ in range(n)]
    for group in fd.FACTOR_GROUPS:
        stacked = np.vstack([z[fid] for fid in fd.descriptors_in_group(group)])
        available = (~np.isnan(stacked)).sum(axis=0)
        mean = np.full(n, np.nan)
        has_any = available > 0
        mean[has_any] = np.nansum(stacked[:, has_any], axis=0) / available[has_any]
        score = zscore(mean)
        columns[f"score__{group}"] = _nullable(score)
        present = ~np.isnan(score)
        present_count += present
        composite += factors.group_weights[group] / total_weight * np.where(present, score, 0.0)
        for i in np.flatnonzero(~present):
            imputed[int(i)].append(group)

    enough = present_count >= ranking.min_factors_present
    composite = np.where(enough, composite, np.nan)
    order = sorted(
        np.flatnonzero(enough).tolist(),
        key=lambda i: (-round(float(composite[i]), TIE_DECIMALS), members[i]),
    )
    rank: List[Optional[int]] = [None] * n
    for place, i in enumerate(order, start=1):
        rank[i] = place

    columns["factors_present"] = present_count.tolist()
    columns["imputed_groups"] = [",".join(g) if enough[i] else "" for i, g in enumerate(imputed)]
    columns["composite"] = _nullable(composite)
    columns["rank"] = rank
    columns["unranked_reason"] = [None if e else REASON_INSUFFICIENT_COVERAGE for e in enough]

    schema: Dict[str, Any] = {
        name: pl.Float64 for name in columns if name.startswith(("raw__", "z__", "score__"))
    }
    schema.update(
        {
            "instrument_id": pl.String,
            "sector": pl.String,
            "factors_present": pl.Int64,
            "imputed_groups": pl.String,
            "composite": pl.Float64,
            "rank": pl.Int64,
            "unranked_reason": pl.String,
        }
    )
    frame = pl.DataFrame(columns, schema={name: schema[name] for name in columns})

    diagnostics.update(
        {
            "members": n,
            "ranked": int(enough.sum()),
            "unranked": int((~enough).sum()),
            "ranked_with_imputed_group": int(sum(1 for i in range(n) if enough[i] and imputed[i])),
            "imputed_by_group": {
                group: int(sum(1 for i in range(n) if enough[i] and group in imputed[i]))
                for group in fd.FACTOR_GROUPS
            },
        }
    )
    return RankingResult(
        as_of=observations.as_of,
        universe_snapshot_id=universe.snapshot_id,
        frame=frame,
        diagnostics=diagnostics,
    )


def _nullable(values: np.ndarray) -> List[Optional[float]]:
    """NaN marks "unknown" inside the numerics; in frames it becomes a real null."""
    return [None if np.isnan(v) else float(v) for v in values]
