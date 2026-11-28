"""M3: gross/net notional, contract netting, concentration, delta exposure."""

from __future__ import annotations

from decimal import Decimal

from cross_broker_risk.domain.exposure import UNCLASSIFIED, aggregate_exposure
from cross_broker_risk.domain.models import InstrumentType, PositionKind
from cross_broker_risk.domain.valuation import value_positions
from tests.support import builders as b


def exposure_of(*positions, quotes=b.DEFAULT_QUOTES, sectors=b.SECTORS):
    valuations = value_positions(positions, quotes, b.NOW, b.VALUATION_RULES, b.MODEL)
    return aggregate_exposure(valuations, sectors)


def group(exposure, key):
    return next(g for g in exposure.contract_groups if g.key == key)


def test_same_contract_at_two_brokers_nets_to_zero_and_keeps_gross():
    exposure = exposure_of(
        b.position(b.FUT_NEAR, 2, account=b.ZR), b.position(b.FUT_NEAR, -2, account=b.UX)
    )
    near = group(exposure, b.FUT_NEAR.instrument_id)
    assert near.net_units == 0 and near.fully_offset
    assert near.notional.net == 0
    assert near.notional.gross == Decimal("4820000.00")
    assert near.accounts == ("upstox:ux-main", "zerodha:zr-main")
    assert exposure.gross_notional == Decimal("4820000.00")
    assert exposure.gross_notional_after_contract_netting == 0
    assert exposure.net_notional == 0


def test_different_expiries_are_not_netted_as_contracts():
    exposure = exposure_of(
        b.position(b.FUT_NEAR, 2, account=b.ZR), b.position(b.FUT_FAR, -2, account=b.UX)
    )
    assert len(exposure.contract_groups) == 2
    assert not any(g.fully_offset for g in exposure.contract_groups)
    # 2 x 50 x 24100 and 2 x 50 x 24220 both survive contract netting.
    assert exposure.gross_notional_after_contract_netting == Decimal("4832000.00")
    assert exposure.gross_notional == Decimal("4832000.00")
    assert exposure.net_notional == Decimal("-12000.00")


def test_call_and_put_on_the_same_underlying_are_separate_contracts():
    exposure = exposure_of(b.position(b.CALL, 1), b.position(b.PUT, -1))
    assert {g.key for g in exposure.contract_groups} == {
        b.CALL.instrument_id,
        b.PUT.instrument_id,
    }


def test_same_isin_on_nse_and_bse_is_one_contract_group():
    exposure = exposure_of(
        b.position(b.ALPHA_NSE, 200, account=b.ZR), b.position(b.ALPHA_BSE, 50, account=b.UX)
    )
    (alpha,) = exposure.contract_groups
    assert alpha.key == "EQ:INE0ALPHA011"
    assert alpha.instrument_type is InstrumentType.EQUITY
    assert alpha.net_units == 250
    # Each line is valued at its own listing's price: 200 x 1500 + 50 x 1499.
    assert alpha.notional.net == Decimal("374950.00")


def test_different_isins_never_net():
    exposure = exposure_of(
        b.position(b.ALPHA_NSE, 10), b.position(b.BETA, -10, kind=PositionKind.CASH_POSITION)
    )
    assert len(exposure.contract_groups) == 2
    assert exposure.gross_notional == Decimal("23000.00")  # 15000 + 8000
    assert exposure.gross_notional_after_contract_netting == Decimal("23000.00")


def test_delta_exposure_adds_cash_futures_and_options_per_underlying():
    exposure = exposure_of(
        b.position(b.FUT_NEAR, 1), b.position(b.FUT_FAR, -1), b.position(b.PUT, 2)
    )
    (index,) = exposure.by_underlying
    assert index.key == "IDX:IDX50" and index.sector == "INDEX"
    assert index.delta_exposure.long == Decimal("1205000.00")
    assert index.delta_exposure.short < Decimal("-1211000.00")  # far future plus long puts
    assert index.delta_exposure.net == exposure.net_delta_exposure
    # The contract view still shows three separate, un-netted contracts.
    assert len(exposure.contract_groups) == 3


def test_sector_shares_sum_to_one_and_do_not_net_across_names():
    exposure = exposure_of(
        b.position(b.ALPHA_NSE, 100),
        b.position(b.BETA, -100, kind=PositionKind.CASH_POSITION),
        b.position(b.FUT_NEAR, 1),
    )
    shares = {s.sector: s.share_of_netted_delta for s in exposure.by_sector}
    # |150000| + |-80000| + |1205000| = 1435000
    assert exposure.netted_delta_by_underlying == Decimal("1435000.00")
    assert shares == {
        "FINANCIALS": Decimal("0.104530"),
        "ENERGY": Decimal("0.055749"),
        "INDEX": Decimal("0.839721"),
    }
    assert sum(shares.values()) == Decimal("1.000000")


def test_two_names_in_one_sector_add_in_absolute_terms():
    sectors = {**b.SECTORS, "EQ:INE0BETAA011": "FINANCIALS"}
    exposure = exposure_of(
        b.position(b.ALPHA_NSE, 100),
        b.position(b.BETA, -100, kind=PositionKind.CASH_POSITION),
        sectors=sectors,
    )
    (financials,) = exposure.by_sector
    assert financials.delta_exposure.net == Decimal("70000.00")  # 150000 - 80000
    assert financials.abs_net_by_underlying == Decimal("230000.00")  # not netted across names
    assert financials.share_of_netted_delta == Decimal("1.000000")


def test_unclassified_underlying_is_reported_not_dropped():
    exposure = exposure_of(b.position(b.BETA, 10), sectors={})
    assert exposure.unclassified_underlyings == ("EQ:INE0BETAA011",)
    assert exposure.by_sector[0].sector == UNCLASSIFIED
    assert exposure.by_sector[0].delta_exposure.net == Decimal("8000.00")


def test_unvalued_positions_are_counted_and_contribute_nothing():
    quotes = {k: v for k, v in b.DEFAULT_QUOTES.items() if k != b.BETA.instrument_id}
    exposure = exposure_of(b.position(b.ALPHA_NSE, 10), b.position(b.BETA, 10), quotes=quotes)
    assert exposure.valued_positions == 1 and exposure.excluded_positions == 1
    assert exposure.gross_notional == Decimal("15000.00")
    assert [u.key for u in exposure.by_underlying] == ["EQ:INE0ALPHA011"]


def test_shares_are_undefined_when_there_is_no_net_delta():
    exposure = exposure_of(
        b.position(b.FUT_NEAR, 1, account=b.ZR), b.position(b.FUT_NEAR, -1, account=b.UX)
    )
    assert exposure.netted_delta_by_underlying == 0
    assert exposure.by_underlying[0].share_of_netted_delta is None
    assert exposure.by_sector[0].share_of_netted_delta is None


def test_empty_book():
    exposure = exposure_of()
    assert exposure.gross_notional == 0 and exposure.net_notional == 0
    assert exposure.contract_groups == () and exposure.by_sector == ()


def test_pledged_collateral_keeps_exposure_and_is_reported_separately():
    exposure = exposure_of(
        b.position(b.ALPHA_NSE, 200),
        b.position(b.ALPHA_NSE, 100, kind=PositionKind.PLEDGED_COLLATERAL),
    )
    assert exposure.pledged_collateral_value == Decimal("150000.00")
    assert exposure.gross_notional == Decimal("450000.00")
    kinds = {k.key: k for k in exposure.by_kind}
    assert kinds["PLEDGED_COLLATERAL"].long == Decimal("150000.00")
    assert kinds["HOLDING"].long == Decimal("300000.00")


def test_uncertainty_sums_known_amounts_and_counts_unknown():
    exposure = exposure_of(b.position(b.ALPHA_NSE, 200), b.position(b.BETA, 10))
    assert exposure.valuation_uncertainty_known == Decimal("100.00")
    assert exposure.valuation_uncertainty_unknown_positions == 1


def test_totals_equal_the_sum_of_their_parts_exactly():
    exposure = exposure_of(
        b.position(b.ALPHA_NSE, 200, account=b.ZR),
        b.position(b.ALPHA_BSE, 50, account=b.UX),
        b.position(b.FUT_NEAR, 2, account=b.ZR),
        b.position(b.FUT_NEAR, -2, account=b.UX),
        b.position(b.FUT_FAR, 1, account=b.UX),
        b.position(b.CALL, -1, account=b.ZR),
        b.position(b.PUT, 2, account=b.UX),
    )
    zero = Decimal(0)
    assert (
        sum((g.notional.gross for g in exposure.contract_groups), zero) == exposure.gross_notional
    )
    assert sum((a.net for a in exposure.by_account), zero) == exposure.net_notional
    assert sum((k.net for k in exposure.by_kind), zero) == exposure.net_notional
    assert (
        sum((u.delta_exposure.net for u in exposure.by_underlying), zero)
        == exposure.net_delta_exposure
    )
    assert (
        sum((s.delta_exposure.net for s in exposure.by_sector), zero) == exposure.net_delta_exposure
    )
