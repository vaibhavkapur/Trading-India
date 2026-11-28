from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from builders import AS_OF, ranking_of, universe_of
from factor_engine.config import PortfolioConfig
from factor_engine.domain.contracts import PortfolioWeights
from factor_engine.domain.money import PPM
from factor_engine.errors import EngineError, ErrorCode
from factor_engine.services.portfolio import (
    PriorHoldings,
    capped_allocation,
    construct_portfolio,
    round_to_ppm,
    waterfill,
)


def cfg(**overrides: object) -> PortfolioConfig:
    fields: Dict[str, object] = {
        "top_n": 4,
        "buffer_rank": 4,
        "weighting": "equal",
        "name_cap": "0.3",
        "sector_cap": "1",
        "turnover_cap": "1",
    }
    fields.update(overrides)
    return PortfolioConfig(**fields)  # type: ignore[arg-type]


def build(
    order: List[str],
    sectors: Dict[str, str],
    config: PortfolioConfig,
    prior: Optional[PriorHoldings] = None,
    unranked: List[str] = [],  # noqa: B006 - never mutated
) -> PortfolioWeights:
    tradable = {name: sectors[name] for name in [*order, *unranked]}
    return construct_portfolio(
        ranking=ranking_of(order, sectors, unranked),
        universe=universe_of(tradable),
        prior=prior or PriorHoldings(),
        cfg=config,
        as_of=AS_OF,
    )


ONE_SECTOR = {name: "X" for name in "ABCDEFGH"}

# --- water-filling -----------------------------------------------------------------------------


def test_waterfill_redistributes_excess_in_proportion() -> None:
    # Proportional split would be 0.5 / 0.333 / 0.167. The first hits its cap; the remaining
    # 0.6 is split 2:1.
    out = waterfill(np.array([3.0, 2.0, 1.0]), np.array([0.4, 0.4, 0.4]), 1.0)
    assert out.tolist() == pytest.approx([0.4, 0.4, 0.2])
    untouched = waterfill(np.array([3.0, 2.0, 1.0]), np.array([1.0, 1.0, 1.0]), 0.6)
    assert untouched.tolist() == pytest.approx([0.3, 0.2, 0.1])


def test_waterfill_edge_cases() -> None:
    assert waterfill(np.array([1.0, 1.0]), np.array([0.5, 0.5]), 0.0).tolist() == [0.0, 0.0]
    assert waterfill(np.array([]), np.array([]), 0.0).tolist() == []
    # Zero preference everywhere: split evenly instead of dividing by zero.
    assert waterfill(np.array([0.0, 0.0]), np.array([1.0, 1.0]), 0.5).tolist() == [0.25, 0.25]
    # An item with no capacity gets nothing.
    assert waterfill(np.array([5.0, 1.0]), np.array([0.0, 1.0]), 0.5).tolist() == [0.0, 0.5]
    with pytest.raises(EngineError) as excinfo:
        waterfill(np.array([1.0, 1.0]), np.array([0.3, 0.3]), 1.0)
    assert excinfo.value.code is ErrorCode.INFEASIBLE_CONSTRAINTS


@given(
    items=st.lists(st.tuples(st.integers(1, 1000), st.integers(0, 1000)), min_size=1, max_size=12),
    fill=st.integers(0, 1000),
)
def test_waterfill_properties(items: List[tuple], fill: int) -> None:
    preference = np.array([p for p, _ in items], dtype=float)
    caps = np.array([c for _, c in items], dtype=float) / 1000.0
    budget = float(caps.sum()) * fill / 1000.0
    out = waterfill(preference, caps, budget)
    assert out.sum() == pytest.approx(budget, abs=1e-9)
    assert (out >= 0.0).all() and (out <= caps + 1e-12).all()
    # Items below their cap share in proportion to preference.
    free = out < caps - 1e-9
    if free.sum() >= 2:
        ratios = out[free] / preference[free]
        assert ratios.max() == pytest.approx(ratios.min(), rel=1e-9, abs=1e-12)
    # No capped item could have received less: every capped item's proportional share,
    # at the rate the free items got, is at least its cap.
    if free.any() and (~free).any():
        rate = (out[free] / preference[free]).max()
        assert (preference[~free] * rate >= caps[~free] - 1e-9).all()


def test_capped_allocation_applies_sector_then_name_caps() -> None:
    sectors = {"A": "X", "B": "X", "C": "X", "D": "X", "E": "Y", "F": "Y"}
    weights, unallocated = capped_allocation(
        {name: 1.0 for name in sectors}, sectors, 0.3, 0.5, 1.0, {}
    )
    # Proportional would put 4/6 in X. X is capped at 0.5; the excess goes to Y.
    assert unallocated == 0.0
    assert [weights[n] for n in "ABCD"] == pytest.approx([0.125] * 4)
    assert [weights[n] for n in "EF"] == pytest.approx([0.25] * 2)


def test_capped_allocation_reports_what_the_caps_cannot_hold() -> None:
    sectors = {"A": "X", "B": "X", "C": "Y"}
    weights, unallocated = capped_allocation(
        {name: 1.0 for name in sectors}, sectors, 0.3, 0.5, 1.0, {}
    )
    assert unallocated == pytest.approx(0.2)  # X holds 0.5, Y's single name holds 0.3
    assert weights == pytest.approx({"A": 0.25, "B": 0.25, "C": 0.3})
    # A frozen holding uses up part of its sector's cap.
    weights, unallocated = capped_allocation(
        {name: 1.0 for name in sectors}, sectors, 0.3, 0.5, 0.6, {"X": 0.4}
    )
    assert weights == pytest.approx({"A": 0.05, "B": 0.05, "C": 0.3})
    assert unallocated == pytest.approx(0.2)


# --- rounding ----------------------------------------------------------------------------------


def test_rounding_gives_leftover_ppm_to_the_largest_remainders() -> None:
    thirds = {"A": 1 / 3, "B": 1 / 3, "C": 1 / 3}
    weights, cash = round_to_ppm(thirds, 0.0, {}, ONE_SECTOR, 400_000, PPM, frozenset())
    assert weights == {"A": 333_334, "B": 333_333, "C": 333_333} and cash == 0  # tie -> by ID
    uneven = {"A": 0.5000004, "B": 0.2999999, "C": 0.1999997}
    weights, cash = round_to_ppm(uneven, 0.0, {}, ONE_SECTOR, 600_000, PPM, frozenset())
    assert weights == {"A": 500_000, "B": 300_000, "C": 200_000} and cash == 0


def test_rounding_never_crosses_a_cap() -> None:
    thirds = {"A": 1 / 3, "B": 1 / 3, "C": 1 / 3}
    weights, cash = round_to_ppm(thirds, 0.0, {}, ONE_SECTOR, 333_333, PPM, frozenset())
    assert weights == {"A": 333_333, "B": 333_333, "C": 333_333} and cash == 1
    sectors = {"A": "X", "B": "X", "C": "Y"}
    exact = {"A": 0.2500004, "B": 0.2499996, "C": 0.5}
    weights, cash = round_to_ppm(exact, 0.0, {}, sectors, 500_000, 500_000, frozenset())
    assert weights == {"A": 250_000, "B": 250_000, "C": 500_000} and cash == 0
    # With sector X capped one ppm lower, the leftover ppm has nowhere to go but cash.
    weights, cash = round_to_ppm(exact, 0.0, {}, sectors, 500_000, 499_999, frozenset())
    assert weights == {"A": 250_000, "B": 249_999, "C": 500_000} and cash == 1
    # ... unless the sector is exempt because a frozen holding already breaches it.
    weights, cash = round_to_ppm(exact, 0.0, {}, sectors, 500_000, 499_999, frozenset({"X"}))
    assert weights == {"A": 250_000, "B": 250_000, "C": 500_000} and cash == 0


def test_rounding_passes_frozen_positions_through() -> None:
    weights, cash = round_to_ppm(
        {"A": 0.3, "B": 0.3},
        0.0,
        {"Z": 400_000},
        {**ONE_SECTOR, "Z": "X"},
        300_000,
        PPM,
        frozenset(),
    )
    assert weights == {"A": 300_000, "B": 300_000} and cash == 0  # Z is added by the caller


# --- construction ------------------------------------------------------------------------------


def test_initial_equal_weight_portfolio() -> None:
    portfolio = build(list("ABCDE"), ONE_SECTOR, cfg())
    assert portfolio.weights_ppm == {"A": 250_000, "B": 250_000, "C": 250_000, "D": 250_000}
    assert portfolio.cash_ppm == 0
    d = portfolio.diagnostics
    assert d["initial_funding"] is True and d["selected"] == 4 and d["entrants"] == 4
    assert d["turnover_cap_binding"] is False
    # One-way turnover is (buys + sells) / 2, so investing all of the cash counts as 50%.
    # The initial funding is exempt from the turnover cap.
    assert d["target_turnover"] == pytest.approx(0.5)
    assert d["planned_turnover"] == pytest.approx(0.5)


def test_rank_linear_weights_with_a_binding_name_cap() -> None:
    portfolio = build(list("ABCD"), ONE_SECTOR, cfg(weighting="rank_linear", name_cap="0.35"))
    # Preference 4:3:2:1 -> 0.4/0.3/0.2/0.1. A is capped at 0.35; the other 0.65 splits 3:2:1.
    assert portfolio.weights_ppm == {"A": 350_000, "B": 325_000, "C": 216_667, "D": 108_333}
    assert portfolio.cash_ppm == 0
    assert portfolio.diagnostics["names_at_cap"] == ["A"]
    assert portfolio.diagnostics["uncapped_max_name_weight"] == pytest.approx(0.4)


def test_sector_cap_binds_and_excess_moves_to_other_sectors() -> None:
    sectors = {"A": "X", "B": "X", "C": "X", "D": "X", "E": "Y", "F": "Y"}
    portfolio = build(list("ABCDEF"), sectors, cfg(top_n=6, buffer_rank=6, sector_cap="0.5"))
    assert portfolio.sector_weights_ppm() == {"X": 500_000, "Y": 500_000}
    assert portfolio.weights_ppm["A"] == 125_000 and portfolio.weights_ppm["E"] == 250_000
    assert portfolio.diagnostics["sectors_at_cap"] == ["X", "Y"]


def test_unranked_instruments_are_never_selected() -> None:
    portfolio = build(["A", "B"], ONE_SECTOR, cfg(name_cap="0.5"), unranked=["C"])
    assert portfolio.weights_ppm == {"A": 500_000, "B": 500_000}


def test_caps_that_cannot_hold_the_portfolio_are_infeasible() -> None:
    with pytest.raises(EngineError) as excinfo:
        build(list("ABC"), ONE_SECTOR, cfg())  # three names x 30% < 100%
    assert excinfo.value.code is ErrorCode.INFEASIBLE_CONSTRAINTS
    assert excinfo.value.details["unallocated_weight"] == pytest.approx(0.1)
    with pytest.raises(EngineError) as excinfo:
        build([], ONE_SECTOR, cfg(), unranked=["A"])
    assert excinfo.value.code is ErrorCode.INFEASIBLE_CONSTRAINTS


EQUAL_ABCD = PriorHoldings(
    weights={name: 0.25 for name in "ABCD"}, cash=0.0, sectors={name: "X" for name in "ABCD"}
)


def test_retention_buffer_keeps_holdings_that_slipped_slightly() -> None:
    order = ["A", "B", "C", "E", "D", "F"]  # D fell to rank 5, E rose to 4
    kept = build(order, ONE_SECTOR, cfg(buffer_rank=6), EQUAL_ABCD)
    assert set(kept.weights_ppm) == set("ABCD")
    assert kept.diagnostics["retained_by_buffer"] == 4 and kept.diagnostics["entrants"] == 0
    assert kept.diagnostics["planned_turnover"] == 0.0
    replaced = build(order, ONE_SECTOR, cfg(buffer_rank=4), EQUAL_ABCD)
    assert set(replaced.weights_ppm) == set("ABCE")
    assert replaced.diagnostics["planned_turnover"] == pytest.approx(0.25)


def test_turnover_cap_blends_toward_the_target() -> None:
    order = list("EFGHABCD")  # a completely new top four
    uncapped = build(order, ONE_SECTOR, cfg(), EQUAL_ABCD)
    assert set(uncapped.weights_ppm) == set("EFGH")
    assert uncapped.diagnostics["planned_turnover"] == pytest.approx(1.0)

    capped = build(order, ONE_SECTOR, cfg(turnover_cap="0.2"), EQUAL_ABCD)
    d = capped.diagnostics
    assert d["turnover_cap_binding"] is True and d["turnover_cap_relaxed"] is False
    assert d["target_turnover"] == pytest.approx(1.0)
    assert 0.1999 <= d["planned_turnover"] <= 0.2  # never over the cap, even after rounding
    assert d["turnover_lambda"] == pytest.approx(0.2, abs=1e-4)
    for old in "ABCD":
        assert capped.weights_ppm[old] == pytest.approx(200_000, abs=2)
    for new in "EFGH":
        assert capped.weights_ppm[new] == pytest.approx(50_000, abs=2)
    assert sum(capped.weights_ppm.values()) + capped.cash_ppm == PPM


def test_turnover_cap_also_scales_down_uninvested_cash() -> None:
    prior = PriorHoldings(weights={"A": 0.2, "B": 0.2}, cash=0.6, sectors={"A": "X", "B": "X"})
    portfolio = build(list("ABCD"), ONE_SECTOR, cfg(turnover_cap="0.3"), prior)
    # Target is 25% each: full move costs 0.5 x (0.05 + 0.05 + 0.25 + 0.25) = 0.30 one-way.
    assert portfolio.cash_ppm <= 20  # essentially fully invested, within the rounding margin
    half = build(list("ABCD"), ONE_SECTOR, cfg(turnover_cap="0.15"), prior)
    assert half.cash_ppm == pytest.approx(300_000, abs=20)
    assert half.diagnostics["planned_turnover"] <= 0.15


DRIFTED = PriorHoldings(
    weights={"A": 0.5, "B": 0.25, "C": 0.25}, cash=0.0, sectors={name: "X" for name in "ABC"}
)


def test_hard_caps_outrank_the_turnover_cap() -> None:
    # A drifted to 50% against a 30% cap. Curing that alone takes 15% one-way turnover (B and
    # C can only absorb 5% each before hitting their own caps; the rest becomes cash).
    portfolio = build(list("ABCD"), ONE_SECTOR, cfg(turnover_cap="0.01"), DRIFTED)
    assert portfolio.weights_ppm == {"A": 300_000, "B": 300_000, "C": 300_000}
    assert portfolio.cash_ppm == 100_000
    d = portfolio.diagnostics
    assert d["cap_cure_applied"] is True and d["cap_cure_turnover"] == pytest.approx(0.15)
    assert d["turnover_cap_relaxed"] is True and d["turnover_lambda"] == 0.0
    assert d["planned_turnover"] == pytest.approx(0.15)


def test_cure_then_blend_within_a_looser_turnover_cap() -> None:
    portfolio = build(list("ABCD"), ONE_SECTOR, cfg(turnover_cap="0.2"), DRIFTED)
    d = portfolio.diagnostics
    assert d["cap_cure_applied"] is True and d["turnover_cap_relaxed"] is False
    assert d["turnover_cap_binding"] is True
    assert 0.1999 <= d["planned_turnover"] <= 0.2
    # Turnover is 0.15 + 0.10 x lambda, so lambda is one half: half-way from the cured
    # portfolio (30/30/30/0, 10% cash) to the target (25/25/25/25).
    assert d["turnover_lambda"] == pytest.approx(0.5, abs=1e-4)
    assert portfolio.weights_ppm["A"] == pytest.approx(275_000, abs=10)
    assert portfolio.weights_ppm["D"] == pytest.approx(125_000, abs=10)
    assert portfolio.cash_ppm == pytest.approx(50_000, abs=10)
    assert max(portfolio.weights_ppm.values()) <= 300_000


def test_frozen_holdings_are_carried_and_exempt_from_caps() -> None:
    sectors = {"Z": "X", "A": "Y", "B": "Y", "C": "W", "D": "W"}
    prior = PriorHoldings(
        weights={"Z": 0.4, "A": 0.3, "B": 0.3},
        cash=0.0,
        frozen=frozenset({"Z"}),
        sectors={"Z": "X", "A": "Y", "B": "Y"},
    )
    portfolio = build(list("ABCD"), sectors, cfg(sector_cap="0.6"), prior)
    # Z cannot be traded, so it stays at 40% (above the 30% name cap) and the other 60% is
    # spread over the four tradable names.
    assert portfolio.weights_ppm == {
        "Z": 400_000,
        "A": 150_000,
        "B": 150_000,
        "C": 150_000,
        "D": 150_000,
    }
    assert portfolio.cap_exempt_instruments == ("Z",) and portfolio.cap_exempt_sectors == ()
    assert portfolio.diagnostics["frozen"] == ["Z"]
    assert portfolio.diagnostics["planned_turnover"] == pytest.approx(0.3)  # Z contributes none

    tight = build(list("ABCD"), sectors, cfg(sector_cap="0.35"), prior)
    assert tight.cap_exempt_sectors == ("X",)  # Z alone exceeds its sector's cap
    assert tight.sector_weights_ppm() == {"W": 300_000, "X": 400_000, "Y": 300_000}


def test_a_frozen_holding_is_not_selected_even_if_ranked() -> None:
    prior = PriorHoldings(
        weights={"A": 0.25}, cash=0.75, frozen=frozenset({"A"}), sectors={"A": "X"}
    )
    portfolio = build(list("ABCDE"), ONE_SECTOR, cfg(name_cap="0.25"), prior)
    assert portfolio.weights_ppm["A"] == 250_000
    assert portfolio.weights_ppm == {
        "A": 250_000,
        "B": 187_500,
        "C": 187_500,
        "D": 187_500,
        "E": 187_500,
    }


def test_held_instrument_without_a_sector_is_rejected() -> None:
    prior = PriorHoldings(weights={"Q": 0.5}, cash=0.5, sectors={})
    with pytest.raises(EngineError) as excinfo:
        build(list("ABCD"), ONE_SECTOR, cfg(), prior)
    assert excinfo.value.code is ErrorCode.INVALID_INPUT


def test_portfolio_id_is_deterministic() -> None:
    first = build(list("ABCDE"), ONE_SECTOR, cfg())
    again = build(list("ABCDE"), ONE_SECTOR, cfg())
    other = build(list("BACDE"), ONE_SECTOR, cfg(weighting="rank_linear"))
    assert first.portfolio_id == again.portfolio_id
    assert first.portfolio_id != other.portfolio_id


# --- properties --------------------------------------------------------------------------------

NAMES = [f"I{i:02d}" for i in range(12)]
SECTORS = {name: "XYZ"[i % 3] for i, name in enumerate(NAMES)}
PROPERTY_CFG = PortfolioConfig(
    top_n=6,
    buffer_rank=8,
    weighting="rank_linear",
    name_cap="0.25",
    sector_cap="0.5",
    turnover_cap="0.2",
)


@given(
    order=st.permutations(NAMES),
    holdings=st.dictionaries(st.sampled_from(NAMES), st.integers(1, 100), max_size=8),
    cash_units=st.integers(0, 60),
    frozen=st.frozensets(st.sampled_from(NAMES), max_size=2),
)
def test_constructed_portfolios_always_satisfy_the_contract(
    order: List[str], holdings: Dict[str, int], cash_units: int, frozen: FrozenSet[str]
) -> None:
    total = sum(holdings.values()) + cash_units
    prior = PriorHoldings()
    if holdings:
        prior = PriorHoldings(
            weights={name: units / total for name, units in holdings.items()},
            cash=cash_units / total,
            frozen=frozen & frozenset(holdings),
            sectors={name: SECTORS[name] for name in holdings},
        )
    ranked = [name for name in order if name not in prior.frozen]  # no price -> not ranked
    try:
        portfolio = build(ranked, SECTORS, PROPERTY_CFG, prior)
    except EngineError as error:
        # The only acceptable refusal: frozen weight leaves too little cap room to invest.
        assert error.code is ErrorCode.INFEASIBLE_CONSTRAINTS and prior.frozen
        return

    portfolio.validate()  # long-only, integer ppm, caps (frozen exempt), exact sum
    assert sum(portfolio.weights_ppm.values()) + portfolio.cash_ppm == PPM
    for name in prior.frozen:
        assert portfolio.weights_ppm[name] == max(1, round(prior.weights[name] * PPM))
    for name, weight in portfolio.weights_ppm.items():
        if name not in prior.frozen:
            assert weight <= PROPERTY_CFG.name_cap_ppm
    d = portfolio.diagnostics
    if not d["initial_funding"] and not d["turnover_cap_relaxed"]:
        assert d["planned_turnover"] <= d["turnover_cap"] + 1e-12
    if d["turnover_cap_relaxed"]:
        assert d["cap_cure_applied"]  # the cap is only ever relaxed to restore a hard cap
    again = build(ranked, SECTORS, PROPERTY_CFG, prior)
    assert again.portfolio_id == portfolio.portfolio_id
