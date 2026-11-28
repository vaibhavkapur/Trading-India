from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from builders import observation_set, universe_of
from factor_engine.config import FactorConfig, RankingConfig
from factor_engine.domain import factor_definitions as fd
from factor_engine.services.ranking import (
    REASON_INSUFFICIENT_COVERAGE,
    RankingResult,
    has_dispersion,
    neutral_zscore,
    rank_universe,
    winsorize,
    zscore,
)

NAN = float("nan")
FACTORS = FactorConfig()
NO_WINSOR = {"winsor_lower_quantile": 0.0, "winsor_upper_quantile": 1.0}
UNIVERSE_WIDE = RankingConfig(neutralization="universe", **NO_WINSOR)  # type: ignore[arg-type]
SECTOR_NEUTRAL = RankingConfig(neutralization="sector", **NO_WINSOR)  # type: ignore[arg-type]


def every_factor(value: Optional[float]) -> Dict[str, Optional[float]]:
    return {factor_id: value for factor_id in fd.FACTOR_IDS}


def rank(
    values: Dict[str, Dict[str, Optional[float]]],
    sectors: Dict[str, str],
    cfg: RankingConfig,
    factors: FactorConfig = FACTORS,
) -> RankingResult:
    return rank_universe(observation_set(values), universe_of(sectors), cfg, factors)


def column(result: RankingResult, name: str) -> Dict[str, object]:
    return dict(zip(result.frame["instrument_id"].to_list(), result.frame[name].to_list()))


# --- building blocks ---------------------------------------------------------------------------


def test_winsorize_replaces_each_tail_with_the_nearest_inside_value() -> None:
    values = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 1000.0])
    clipped, bounds = winsorize(values, 0.1, 0.9)  # one value in each tail of ten
    assert bounds == (2.0, 9.0)  # observed values: the outlier does not move the bound
    assert clipped.tolist() == [2.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 9.0]
    assert values[-1] == 1000.0  # the input is not modified
    # 5% of ten values is less than one value, so nothing is clipped.
    unclipped, none = winsorize(values, 0.05, 0.95)
    assert none is None and unclipped.tolist() == values.tolist()
    # 5% of twenty is exactly one.
    twenty = np.arange(1.0, 21.0)
    assert winsorize(twenty, 0.05, 0.95)[1] == (2.0, 19.0)
    # 5% of seventy (the fixture's universe size) rounds down to three.
    assert winsorize(np.arange(1.0, 71.0), 0.05, 0.95)[1] == (4.0, 67.0)


def test_winsorize_ignores_missing_values_and_can_be_disabled() -> None:
    values = np.array([NAN, 1.0, 2.0, 3.0, 100.0])
    clipped, bounds = winsorize(values, 0.25, 0.75)  # one of the four present values per tail
    assert bounds == (2.0, 3.0)
    assert math.isnan(clipped[0]) and clipped[1:].tolist() == [2.0, 2.0, 3.0, 3.0]
    untouched, none = winsorize(values, 0.0, 1.0)
    assert none is None and untouched[4] == 100.0
    lonely, none = winsorize(np.array([NAN, 5.0]), 0.05, 0.95)
    assert none is None and lonely[1] == 5.0
    collapsed, bounds = winsorize(np.array([1.0, 2.0, 3.0, 4.0, 5.0]), 0.45, 0.55)
    assert bounds == (3.0, 3.0) and collapsed.tolist() == [3.0] * 5  # overlapping tails


def test_zscore_uses_sample_standard_deviation() -> None:
    assert zscore(np.array([1.0, 2.0, 3.0])).tolist() == [-1.0, 0.0, 1.0]
    out = zscore(np.array([2.0, NAN, 4.0]))
    assert out[0] == pytest.approx(-math.sqrt(0.5)) and math.isnan(out[1])
    assert zscore(np.array([7.0, 7.0, 7.0])).tolist() == [0.0, 0.0, 0.0]  # no dispersion
    assert zscore(np.array([7.0, NAN])).tolist()[0] == 0.0  # a single value is neutral
    assert np.isnan(zscore(np.array([NAN, NAN]))).all()


def test_floating_point_noise_is_not_treated_as_dispersion() -> None:
    noisy = np.array([0.1 + 0.2, 0.3, 0.3])  # 0.30000000000000004 vs 0.3
    assert noisy[0] != noisy[1]
    assert not has_dispersion(noisy)
    assert zscore(noisy).tolist() == [0.0, 0.0, 0.0]
    assert has_dispersion(np.array([0.3, 0.3000001]))
    assert not has_dispersion(np.array([0.0, 0.0]))


def test_sector_neutral_zscores_and_universe_fallback() -> None:
    values = np.array([1.0, 2.0, 3.0, 4.0, 101.0, 102.0, 103.0, 104.0, 50.0, 60.0])
    sectors = np.array(["X"] * 4 + ["Y"] * 4 + ["Z"] * 2, dtype=object)
    out, scopes = neutral_zscore(values, sectors, "sector", 4)
    assert scopes == {"X": "sector", "Y": "sector", "Z": "universe"}
    assert out[:4].tolist() == pytest.approx(out[4:8].tolist())  # the level difference is gone
    assert out[:4].sum() == pytest.approx(0.0, abs=1e-12)
    assert out[8:].tolist() == pytest.approx(zscore(values)[8:].tolist())  # too small: fallback
    universe_wide, none = neutral_zscore(values, sectors, "universe", 4)
    assert none == {} and universe_wide.tolist() == pytest.approx(zscore(values).tolist())


# --- ranking -----------------------------------------------------------------------------------

EIGHT = {f"I{i}": every_factor(float(i)) for i in range(1, 9)}
TWO_SECTORS = {f"I{i}": ("X" if i <= 4 else "Y") for i in range(1, 9)}


def test_higher_descriptors_rank_better() -> None:
    result = rank(EIGHT, TWO_SECTORS, UNIVERSE_WIDE)
    assert result.ranked_ids() == ["I8", "I7", "I6", "I5", "I4", "I3", "I2", "I1"]
    assert result.frame["rank"].to_list() == [8, 7, 6, 5, 4, 3, 2, 1]
    assert result.diagnostics["ranked"] == 8 and result.diagnostics["unranked"] == 0


def test_sector_neutral_ranking_removes_the_sector_level() -> None:
    # Sector Y is uniformly four units higher. Within-sector standing is identical, so each
    # pair ties and the tie goes to the lower instrument ID.
    result = rank(EIGHT, TWO_SECTORS, SECTOR_NEUTRAL)
    assert result.ranked_ids() == ["I4", "I8", "I3", "I7", "I2", "I6", "I1", "I5"]
    composite = column(result, "composite")
    assert composite["I4"] == pytest.approx(composite["I8"], abs=1e-12)
    scopes = result.diagnostics["zscore_scope"]["earnings_yield"]
    assert scopes == {"X": "sector", "Y": "sector"}


def test_ties_are_broken_by_instrument_id() -> None:
    values = {
        "B": every_factor(1.0),
        "A": every_factor(1.0),
        "C": every_factor(2.0),
        "D": every_factor(0.0),
    }
    result = rank(values, {name: "X" for name in values}, UNIVERSE_WIDE)
    assert result.ranked_ids() == ["C", "A", "B", "D"]


def test_winsorisation_limits_the_pull_of_an_outlier() -> None:
    values = {f"I{i:02d}": every_factor(float(i)) for i in range(1, 21)}
    values["I20"] = every_factor(1e6)
    sectors = {name: "X" for name in values}
    raw = rank(values, sectors, UNIVERSE_WIDE)
    clipped = rank(values, sectors, RankingConfig(neutralization="universe"))
    z_raw = [abs(z) for z in raw.frame["z__earnings_yield"].to_list()]
    z_clipped = [abs(z) for z in clipped.frame["z__earnings_yield"].to_list()]
    assert max(z_raw) > 4.0 and sorted(z_raw)[-2] < 0.3  # one name carries all the dispersion
    assert max(z_clipped) < 2.0
    assert clipped.ranked_ids()[:2] == ["I19", "I20"]  # the outlier now ties with the runner-up
    assert column(clipped, "raw__earnings_yield")["I20"] == 1e6  # the raw value is kept
    assert clipped.diagnostics["winsor_bounds"]["earnings_yield"] == [2.0, 19.0]


def test_missing_value_policy() -> None:
    price_only = {"momentum_12_1": 3.0, "small_size": 3.0, "low_volatility": 3.0}
    values: Dict[str, Dict[str, Optional[float]]] = {
        "FULL1": every_factor(1.0),
        "FULL2": every_factor(2.0),
        "FULL3": every_factor(4.0),
        "THREE": dict(price_only),  # value and quality groups missing
        "TWO": {"momentum_12_1": 9.0, "small_size": 9.0},  # only two of five groups
        "HALF": {**every_factor(2.5), "book_to_price": None},  # one of two value descriptors
        "NONE": {},
    }
    result = rank(values, {name: "X" for name in values}, UNIVERSE_WIDE)
    rank_of, composite = column(result, "rank"), column(result, "composite")
    reason, imputed = column(result, "unranked_reason"), column(result, "imputed_groups")
    present = column(result, "factors_present")

    # Below the minimum of three groups: unranked, with a reason, and no composite at all.
    for name in ("TWO", "NONE"):
        assert rank_of[name] is None and composite[name] is None
        assert reason[name] == REASON_INSUFFICIENT_COVERAGE
    assert present["TWO"] == 2 and present["NONE"] == 0
    assert set(result.ranked_ids()) == {"FULL1", "FULL2", "FULL3", "THREE", "HALF"}
    assert sorted(r for r in rank_of.values() if r is not None) == [1, 2, 3, 4, 5]

    # Exactly three groups: ranked, the two missing groups imputed at the neutral 0 and flagged.
    assert imputed["THREE"] == "value,quality" and present["THREE"] == 3
    scores = [column(result, f"score__{g}")["THREE"] for g in ("momentum", "size", "volatility")]
    assert composite["THREE"] == pytest.approx(sum(scores) / 5)  # type: ignore[arg-type]
    assert column(result, "score__value")["THREE"] is None  # the frame keeps it missing

    # A group with one of its two descriptors missing is scored from the other; no imputation.
    assert imputed["HALF"] == "" and present["HALF"] == 5
    assert column(result, "z__book_to_price")["HALF"] is None
    assert column(result, "score__value")["HALF"] is not None

    assert result.diagnostics["ranked_with_imputed_group"] == 1
    assert result.diagnostics["imputed_by_group"] == {
        "value": 1,
        "momentum": 0,
        "quality": 1,
        "size": 0,
        "volatility": 0,
    }
    assert result.diagnostics["missing"]["earnings_yield"] == 3  # THREE, TWO, NONE


def test_minimum_coverage_is_configurable() -> None:
    values = {"A": every_factor(1.0), "B": every_factor(2.0), "C": {"momentum_12_1": 5.0}}
    sectors = {name: "X" for name in values}
    strict = RankingConfig(neutralization="universe", min_factors_present=5, **NO_WINSOR)  # type: ignore[arg-type]
    lenient = RankingConfig(neutralization="universe", min_factors_present=1, **NO_WINSOR)  # type: ignore[arg-type]
    assert "C" not in rank(values, sectors, strict).ranked_ids()
    assert "C" in rank(values, sectors, lenient).ranked_ids()


def test_group_weights_drive_the_composite() -> None:
    values = {
        "CHEAP": {**every_factor(0.0), "earnings_yield": 9.0, "book_to_price": 9.0},
        "FAST": {**every_factor(0.0), "momentum_12_1": 9.0},
        "DULL": every_factor(0.0),
    }
    sectors = {name: "X" for name in values}
    only_value = FactorConfig(group_weights={g: float(g == "value") for g in fd.FACTOR_GROUPS})
    only_momentum = FactorConfig(
        group_weights={g: float(g == "momentum") for g in fd.FACTOR_GROUPS}
    )
    assert rank(values, sectors, UNIVERSE_WIDE, only_value).ranked_ids()[0] == "CHEAP"
    assert rank(values, sectors, UNIVERSE_WIDE, only_momentum).ranked_ids()[0] == "FAST"


def test_observations_outside_the_universe_are_ignored() -> None:
    values = {**EIGHT, "OUTSIDER": every_factor(1e9)}
    with_outsider = rank_universe(
        observation_set(values), universe_of(TWO_SECTORS), UNIVERSE_WIDE, FACTORS
    )
    assert with_outsider.frame.equals(rank(EIGHT, TWO_SECTORS, UNIVERSE_WIDE).frame)


# --- invariance to units -----------------------------------------------------------------------

NAMES = [f"I{i:02d}" for i in range(12)]
SECTORS = {name: "XYZ"[i % 3] for i, name in enumerate(NAMES)}
cell = st.one_of(st.none(), st.integers(min_value=-400, max_value=400).map(lambda v: v / 8))
table = st.fixed_dictionaries(
    {name: st.fixed_dictionaries({f: cell for f in fd.FACTOR_IDS}) for name in NAMES}
)
scales = st.fixed_dictionaries(
    {f: st.sampled_from([100.0, 0.01, 3.7, 1e-7, 12345.678]) for f in fd.FACTOR_IDS}
)
shifts = st.fixed_dictionaries(
    {f: st.sampled_from([0.0, math.log(1e7), -3.3]) for f in fd.FACTOR_IDS}
)


@given(values=table, scale=scales, shift=shifts, sector_neutral=st.booleans())
def test_ranks_are_invariant_to_positive_affine_unit_changes(
    values: Dict[str, Dict[str, Optional[float]]],
    scale: Dict[str, float],
    shift: Dict[str, float],
    sector_neutral: bool,
) -> None:
    """Percent instead of ratio, crore instead of rupees (a shift of a log), and so on."""
    cfg = RankingConfig(
        winsor_lower_quantile=0.1,  # clips one value per tail of up to twelve
        winsor_upper_quantile=0.9,
        neutralization="sector" if sector_neutral else "universe",
        min_sector_size=3,
    )
    rescaled = {
        name: {f: None if v is None else v * scale[f] + shift[f] for f, v in row.items()}
        for name, row in values.items()
    }
    original = rank(values, SECTORS, cfg)
    changed = rank(rescaled, SECTORS, cfg)
    assert changed.frame["rank"].to_list() == original.frame["rank"].to_list()
    assert changed.frame["imputed_groups"].to_list() == original.frame["imputed_groups"].to_list()


def test_rank_one_is_best_and_ranks_are_dense() -> None:
    result = rank(EIGHT, TWO_SECTORS, RankingConfig())
    ranks: List[int] = sorted(result.frame["rank"].to_list())
    assert ranks == list(range(1, 9))
    best = result.ranked_ids()[0]
    assert column(result, "composite")[best] == max(result.frame["composite"].to_list())
