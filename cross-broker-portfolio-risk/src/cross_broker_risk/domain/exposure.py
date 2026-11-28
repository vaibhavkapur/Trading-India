"""M3: gross/net notional, concentration and delta exposure.

Three different things are kept apart on purpose:

* **Gross notional** sums every position line's absolute notional. A long
  future at one broker and a short future at another both count in full, so
  the offset never hides the size of the book.
* **Contract netting** nets only economically equivalent positions: the same
  ISIN in cash, or the very same derivative contract. A December future does
  not net against a January future.
* **Delta exposure by underlying** adds first-order sensitivities of cash,
  futures and options on the same underlying. It is a sensitivity measure,
  not a claim that those positions offset; calendar and basis risk remain
  visible in the gross figures.

Concentration shares use the absolute net delta exposure per underlying as
the denominator. A sector's share is the sum of the absolute nets of its
underlyings, so two different names in one sector never net each other.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Optional

from cross_broker_risk.domain.models import (
    Bucket,
    ContractGroup,
    InstrumentType,
    PositionKind,
    RiskExposure,
    SectorExposure,
    UnderlyingExposure,
    Valuation,
)
from cross_broker_risk.domain.money import ZERO, ratio

UNCLASSIFIED = "UNCLASSIFIED"


class _Accumulator:
    def __init__(self) -> None:
        self.long = ZERO
        self.short = ZERO
        self.count = 0

    def add(self, amount: Decimal) -> None:
        if amount >= 0:
            self.long += amount
        else:
            self.short += amount
        self.count += 1

    def bucket(self, key: str) -> Bucket:
        return Bucket(key, self.long, self.short, self.count)


def _share(part: Decimal, whole: Decimal) -> Optional[Decimal]:
    return ratio(part / whole) if whole > 0 else None


def sector_of(underlying_key: str, sectors: Mapping[str, str]) -> str:
    return sectors.get(underlying_key, UNCLASSIFIED)


def aggregate_exposure(valuations: Sequence[Valuation], sectors: Mapping[str, str]) -> RiskExposure:
    valued = [v for v in valuations if v.valued]

    groups: dict[str, _Accumulator] = defaultdict(_Accumulator)
    group_units: dict[str, Decimal] = defaultdict(lambda: ZERO)
    group_accounts: dict[str, set[str]] = defaultdict(set)
    group_type: dict[str, InstrumentType] = {}
    underlying_delta: dict[str, _Accumulator] = defaultdict(_Accumulator)
    by_kind: dict[str, _Accumulator] = defaultdict(_Accumulator)
    by_account: dict[str, _Accumulator] = defaultdict(_Accumulator)

    gross_notional = ZERO
    net_notional = ZERO
    gross_delta = ZERO
    net_delta = ZERO
    pledged_value = ZERO
    uncertainty_known = ZERO
    uncertainty_unknown = 0

    for valuation in valued:
        position = valuation.position
        notional = valuation.notional
        delta_exposure = valuation.delta_exposure
        assert notional is not None and delta_exposure is not None

        gross_notional += abs(notional)
        net_notional += notional
        gross_delta += abs(delta_exposure)
        net_delta += delta_exposure

        group_key = position.instrument.economic_key
        groups[group_key].add(notional)
        group_units[group_key] += position.units
        group_accounts[group_key].add(position.account.key)
        group_type[group_key] = position.instrument.instrument_type

        underlying_delta[position.underlying.economic_key].add(delta_exposure)
        by_kind[position.kind.value].add(notional)
        by_account[position.account.key].add(notional)

        if position.kind is PositionKind.PLEDGED_COLLATERAL:
            pledged_value += notional
        if valuation.value_uncertainty is None:
            uncertainty_unknown += 1
        else:
            uncertainty_known += valuation.value_uncertainty

    contract_groups = tuple(
        ContractGroup(
            key=key,
            instrument_type=group_type[key],
            net_units=group_units[key],
            notional=groups[key].bucket(key),
            accounts=tuple(sorted(group_accounts[key])),
        )
        for key in sorted(groups)
    )
    gross_after_netting = sum((abs(g.notional.net) for g in contract_groups), ZERO)

    underlying_buckets = {key: acc.bucket(key) for key, acc in underlying_delta.items()}
    netted_delta = sum((abs(b.net) for b in underlying_buckets.values()), ZERO)

    by_underlying = tuple(
        UnderlyingExposure(
            key=key,
            sector=sector_of(key, sectors),
            delta_exposure=underlying_buckets[key],
            share_of_netted_delta=_share(abs(underlying_buckets[key].net), netted_delta),
        )
        for key in sorted(underlying_buckets)
    )

    sector_acc: dict[str, _Accumulator] = defaultdict(_Accumulator)
    sector_abs_net: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for valuation in valued:
        assert valuation.delta_exposure is not None
        sector = sector_of(valuation.position.underlying.economic_key, sectors)
        sector_acc[sector].add(valuation.delta_exposure)
    for underlying in by_underlying:
        sector_abs_net[underlying.sector] += abs(underlying.delta_exposure.net)

    by_sector = tuple(
        SectorExposure(
            sector=sector,
            delta_exposure=sector_acc[sector].bucket(sector),
            abs_net_by_underlying=sector_abs_net[sector],
            share_of_netted_delta=_share(sector_abs_net[sector], netted_delta),
        )
        for sector in sorted(sector_acc)
    )

    return RiskExposure(
        gross_notional=gross_notional,
        net_notional=net_notional,
        gross_notional_after_contract_netting=gross_after_netting,
        gross_delta_exposure=gross_delta,
        net_delta_exposure=net_delta,
        netted_delta_by_underlying=netted_delta,
        pledged_collateral_value=pledged_value,
        valuation_uncertainty_known=uncertainty_known,
        valuation_uncertainty_unknown_positions=uncertainty_unknown,
        contract_groups=contract_groups,
        by_underlying=by_underlying,
        by_sector=by_sector,
        by_kind=tuple(by_kind[k].bucket(k) for k in sorted(by_kind)),
        by_account=tuple(by_account[k].bucket(k) for k in sorted(by_account)),
        valued_positions=len(valued),
        excluded_positions=len(valuations) - len(valued),
        unclassified_underlyings=tuple(u.key for u in by_underlying if u.sector == UNCLASSIFIED),
    )
