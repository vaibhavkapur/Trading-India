"""M2: map prices and multipliers onto positions, with freshness and
uncertainty rules.

Rules
-----
* Mark price is the last traded price. If there is no last price but both
  bid and ask exist, the mid is used and the basis is recorded as ``MID``.
* Price age is measured from the exchange timestamp when the source supplies
  one, otherwise from local receive time (recorded as the timestamp basis).
* A price older than ``quote_stale_after_seconds`` is still used but flagged
  ``PRICE_STALE``. A missing price, or one dated after the valuation time,
  makes the position unvalued: it is excluded from every aggregate and
  reported, never treated as zero.
* Per-unit price uncertainty is the half bid-ask spread. Without a two-sided
  quote the uncertainty is unknown (``None``), not zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from typing import Optional

from cross_broker_risk.domain.models import (
    Position,
    PositionKind,
    PriceMark,
    PriceStatus,
    Quote,
    Valuation,
)
from cross_broker_risk.domain.money import ONE, money, ratio
from cross_broker_risk.domain.options import (
    OptionModel,
    implied_volatility,
    time_to_expiry_years,
)
from cross_broker_risk.errors import ErrorCode


@dataclass(frozen=True)
class ValuationRules:
    quote_stale_after_seconds: int
    risk_free_rate: Decimal
    expiry_time_ist: time


def mark_price(
    instrument_id: str,
    quote: Optional[Quote],
    valuation_time: datetime,
    rules: ValuationRules,
) -> PriceMark:
    if quote is None:
        return PriceMark(instrument_id, PriceStatus.MISSING, detail="no quote for instrument")

    if quote.last is not None:
        price, basis = quote.last, "LAST"
    elif quote.bid is not None and quote.ask is not None:
        price, basis = (quote.bid + quote.ask) / 2, "MID"
    else:
        return PriceMark(
            instrument_id,
            PriceStatus.MISSING,
            source=quote.source,
            detail="quote has neither a last price nor a two-sided market",
        )

    if quote.exchange_ts is not None:
        observed_at, timestamp_basis = quote.exchange_ts, "EXCHANGE"
    else:
        observed_at, timestamp_basis = quote.receive_ts, "RECEIVE"

    age = int((valuation_time - observed_at).total_seconds())
    if age < 0:
        return PriceMark(
            instrument_id,
            PriceStatus.MISSING,
            timestamp_basis=timestamp_basis,
            age_seconds=age,
            source=quote.source,
            detail="quote is dated after the valuation time",
        )

    uncertainty = (
        (quote.ask - quote.bid) / 2 if quote.bid is not None and quote.ask is not None else None
    )
    stale = age > rules.quote_stale_after_seconds
    return PriceMark(
        instrument_id=instrument_id,
        status=PriceStatus.STALE if stale else PriceStatus.FRESH,
        price=price,
        basis=basis,
        timestamp_basis=timestamp_basis,
        age_seconds=age,
        unit_uncertainty=uncertainty,
        source=quote.source,
    )


def value_position(
    position: Position,
    quotes: Mapping[str, Quote],
    valuation_time: datetime,
    rules: ValuationRules,
    option_model: OptionModel,
) -> Valuation:
    instrument = position.instrument
    exclusions: list[ErrorCode] = []
    flags: list[ErrorCode] = []

    mark = mark_price(
        instrument.instrument_id, quotes.get(instrument.instrument_id), valuation_time, rules
    )
    if mark.status is PriceStatus.MISSING:
        exclusions.append(ErrorCode.PRICE_MISSING)
    elif mark.status is PriceStatus.STALE:
        flags.append(ErrorCode.PRICE_STALE)

    tte: Optional[Decimal] = None
    if instrument.is_derivative:
        assert instrument.expiry is not None  # enforced by the instrument master contract
        tte = time_to_expiry_years(instrument.expiry, rules.expiry_time_ist, valuation_time)
        if tte is None:
            exclusions.append(ErrorCode.INSTRUMENT_EXPIRED)

    underlying_mark: Optional[PriceMark] = None
    if position.kind is PositionKind.OPTION:
        underlying_id = position.underlying.instrument_id
        underlying_mark = mark_price(
            underlying_id, quotes.get(underlying_id), valuation_time, rules
        )
        if underlying_mark.status is PriceStatus.MISSING:
            exclusions.append(ErrorCode.UNDERLYING_PRICE_MISSING)
        elif underlying_mark.status is PriceStatus.STALE:
            flags.append(ErrorCode.UNDERLYING_PRICE_STALE)

    def excluded() -> Valuation:
        return Valuation(
            position=position,
            mark=mark,
            underlying_mark=underlying_mark,
            notional=None,
            market_value=None,
            delta=None,
            delta_exposure=None,
            implied_vol=None,
            time_to_expiry_years=tte,
            value_uncertainty=None,
            exclusion_reasons=tuple(exclusions),
            flags=tuple(flags),
        )

    if exclusions:
        return excluded()

    assert mark.price is not None
    units = position.units
    implied_vol: Optional[Decimal] = None
    market_value: Optional[Decimal]

    if position.kind is PositionKind.OPTION:
        assert underlying_mark is not None and underlying_mark.price is not None
        assert instrument.strike is not None and instrument.right is not None
        assert tte is not None
        spot = underlying_mark.price
        solved = implied_volatility(
            option_model,
            instrument.right,
            float(mark.price),
            float(spot),
            float(instrument.strike),
            float(tte),
            float(rules.risk_free_rate),
        )
        if solved is None:
            exclusions.append(ErrorCode.GREEKS_UNAVAILABLE)
            return excluded()
        implied_vol = ratio(Decimal(repr(solved)))
        _, model_delta = option_model.value(
            instrument.right,
            float(spot),
            float(instrument.strike),
            float(tte),
            float(rules.risk_free_rate),
            float(implied_vol),
        )
        delta = ratio(Decimal(repr(model_delta)))
        notional = money(units * spot)
        market_value = money(units * mark.price)
        delta_exposure = money(units * delta * spot)
    elif position.kind is PositionKind.FUTURE:
        # A future is margined and marked to market daily; without trade
        # prices its carrying value is not knowable here, so only the
        # notional is reported.
        delta = ONE
        notional = money(units * mark.price)
        market_value = None
        delta_exposure = notional
    else:
        delta = ONE
        notional = money(units * mark.price)
        market_value = notional
        delta_exposure = notional

    if mark.unit_uncertainty is None:
        value_uncertainty = None
        flags.append(ErrorCode.UNCERTAINTY_UNKNOWN)
    else:
        value_uncertainty = money(abs(units) * mark.unit_uncertainty)

    return Valuation(
        position=position,
        mark=mark,
        underlying_mark=underlying_mark,
        notional=notional,
        market_value=market_value,
        delta=delta,
        delta_exposure=delta_exposure,
        implied_vol=implied_vol,
        time_to_expiry_years=tte,
        value_uncertainty=value_uncertainty,
        exclusion_reasons=(),
        flags=tuple(flags),
    )


def value_positions(
    positions: Sequence[Position],
    quotes: Mapping[str, Quote],
    valuation_time: datetime,
    rules: ValuationRules,
    option_model: OptionModel,
) -> tuple[Valuation, ...]:
    return tuple(value_position(p, quotes, valuation_time, rules, option_model) for p in positions)
