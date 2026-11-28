"""Effective-dated Indian cash-equity charges.

This is a fixture implementation of the ``FeeSchedule`` and ``ChargeBreakdown``
contracts that the tax and cost engine will own. It models the components that appear on
a delivery contract note: brokerage, securities transaction tax, exchange transaction
charges, the SEBI turnover fee, stamp duty and GST on the service components. Rates,
which sides pay them, caps and rounding all come from the schedule, never from code.

A fill on a date that no schedule covers is an error. Assuming zero would overstate
returns without anyone noticing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any, Protocol

from .._version import SCHEMA_VERSION
from ..errors import BacktestError, ErrorCode, invalid, require
from .contracts import ChargeBreakdown, Instrument, Side, check_schema_version
from .money import ROUNDING_MODES, bps, fmt_e4, parse_fraction, round_fraction, to_e4
from .timeutil import parse_date

RATE_COMPONENTS = ("brokerage", "stt", "exchange_txn", "sebi", "stamp_duty")
ZERO_SCHEDULE_ID = "ZERO-COST"


def _fraction_text(value: Fraction) -> str:
    """An exact decimal string for a fraction that came from a decimal string."""
    text = format(Decimal(value.numerator) / Decimal(value.denominator), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


@dataclass(frozen=True)
class RateComponent:
    """A charge proportional to traded value, paid on the listed sides, optionally capped."""

    name: str
    rate: Fraction
    sides: frozenset
    cap_e4: int | None = None

    def raw_amount(self, side: Side, notional_e4: int) -> Fraction:
        if side not in self.sides:
            return Fraction(0)
        amount = self.rate * notional_e4
        if self.cap_e4 is not None:
            amount = min(amount, Fraction(self.cap_e4))
        return amount

    def to_dict(self) -> dict[str, Any]:
        return {
            "rate_bps": _fraction_text(self.rate * 10_000),
            "sides": sorted(side.value for side in self.sides),
            "cap": None if self.cap_e4 is None else fmt_e4(self.cap_e4),
        }

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any]) -> RateComponent:
        require(isinstance(data, Mapping), f"fee component {name} is not an object")
        require("rate_bps" in data, f"fee component {name} has no rate_bps")
        rate = bps(data["rate_bps"], f"{name} rate_bps")
        require(rate >= 0, f"fee component {name} has a negative rate")
        try:
            sides = frozenset(Side(str(item)) for item in data.get("sides", ("BUY", "SELL")))
        except ValueError as exc:
            raise invalid(f"fee component {name} lists an unknown side") from exc
        cap = data.get("cap")
        cap_e4 = None if cap is None else to_e4(cap, f"{name} cap")
        require(cap_e4 is None or cap_e4 >= 0, f"fee component {name} has a negative cap")
        return cls(name=name, rate=rate, sides=sides, cap_e4=cap_e4)


@dataclass(frozen=True)
class FeeSchedule:
    """All charges for one exchange, segment and product over a date range."""

    schedule_id: str
    broker: str
    exchange: str
    segment: str
    product: str
    effective_from: date
    effective_to: date | None
    source: str
    verified: bool
    components: Mapping[str, RateComponent]
    gst_rate: Fraction
    gst_base: tuple[str, ...]
    rounding_quantum_e4: int
    rounding_mode: str
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        where = {"schedule_id": self.schedule_id}
        require(bool(self.schedule_id), "fee schedule has no schedule_id")
        require(
            set(self.components) == set(RATE_COMPONENTS),
            "fee schedule must define exactly the known components",
            expected=list(RATE_COMPONENTS),
            found=sorted(self.components),
            **where,
        )
        require(
            self.effective_to is None or self.effective_to >= self.effective_from,
            "fee schedule ends before it starts",
            **where,
        )
        require(self.gst_rate >= 0, "GST rate is negative", **where)
        require(
            set(self.gst_base) <= set(RATE_COMPONENTS),
            "GST base names an unknown component",
            **where,
        )
        require(self.rounding_quantum_e4 > 0, "rounding quantum must be positive", **where)
        require(self.rounding_mode in ROUNDING_MODES, "unknown rounding mode", **where)

    def covers(self, day: date) -> bool:
        return self.effective_from <= day and (
            self.effective_to is None or day <= self.effective_to
        )

    def charges(self, side: Side, notional_e4: int) -> ChargeBreakdown:
        """Charges on one fill. Each component is rounded on its own, then GST is added."""
        require(notional_e4 >= 0, "traded value is negative", schedule_id=self.schedule_id)
        amounts = {
            name: round_fraction(
                self.components[name].raw_amount(side, notional_e4),
                self.rounding_quantum_e4,
                self.rounding_mode,
            )
            for name in RATE_COMPONENTS
        }
        gst_base = sum(amounts[name] for name in self.gst_base)
        gst = round_fraction(self.gst_rate * gst_base, self.rounding_quantum_e4, self.rounding_mode)
        return ChargeBreakdown(
            schedule_id=self.schedule_id,
            brokerage_e4=amounts["brokerage"],
            stt_e4=amounts["stt"],
            exchange_txn_e4=amounts["exchange_txn"],
            sebi_e4=amounts["sebi"],
            stamp_duty_e4=amounts["stamp_duty"],
            gst_e4=gst,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "schedule_id": self.schedule_id,
            "broker": self.broker,
            "exchange": self.exchange,
            "segment": self.segment,
            "product": self.product,
            "effective_from": self.effective_from.isoformat(),
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "source": self.source,
            "verified": self.verified,
            "rounding": {
                "quantum": fmt_e4(self.rounding_quantum_e4),
                "mode": self.rounding_mode,
            },
            "components": {name: self.components[name].to_dict() for name in RATE_COMPONENTS},
            "gst": {
                "rate_pct": _fraction_text(self.gst_rate * 100),
                "base": list(self.gst_base),
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FeeSchedule:
        what = "fee schedule"
        check_schema_version(data, what)
        try:
            components_in = data["components"]
            require(isinstance(components_in, Mapping), "fee schedule components is not an object")
            rounding = data["rounding"]
            gst = data["gst"]
            effective_to = data.get("effective_to")
            verified = data["verified"]
            require(isinstance(verified, bool), "fee schedule 'verified' must be true or false")
            return cls(
                schedule_id=str(data["schedule_id"]),
                broker=str(data["broker"]),
                exchange=str(data["exchange"]),
                segment=str(data["segment"]),
                product=str(data["product"]),
                effective_from=parse_date(data["effective_from"], "effective_from"),
                effective_to=(
                    None if effective_to is None else parse_date(effective_to, "effective_to")
                ),
                source=str(data["source"]),
                verified=verified,
                components={
                    name: RateComponent.from_dict(name, body)
                    for name, body in components_in.items()
                },
                gst_rate=parse_fraction(gst["rate_pct"], "gst rate_pct") / 100,
                gst_base=tuple(str(item) for item in gst["base"]),
                rounding_quantum_e4=to_e4(rounding["quantum"], "rounding quantum"),
                rounding_mode=str(rounding["mode"]),
            )
        except KeyError as exc:
            raise invalid(f"fee schedule is missing field {exc.args[0]!r}") from exc


class FeeScheduleBook:
    """The schedules of a dataset, selected by exchange, segment, product and date."""

    def __init__(self, schedules: Sequence[FeeSchedule]) -> None:
        self._schedules = tuple(
            sorted(schedules, key=lambda s: (s.exchange, s.segment, s.product, s.effective_from))
        )
        ids = [schedule.schedule_id for schedule in self._schedules]
        require(len(ids) == len(set(ids)), "duplicate fee schedule_id")
        for earlier, later in zip(self._schedules, self._schedules[1:]):
            same_key = (earlier.exchange, earlier.segment, earlier.product) == (
                later.exchange,
                later.segment,
                later.product,
            )
            if same_key and (
                earlier.effective_to is None or earlier.effective_to >= later.effective_from
            ):
                raise invalid(
                    "fee schedules overlap",
                    first=earlier.schedule_id,
                    second=later.schedule_id,
                )

    def __len__(self) -> int:
        return len(self._schedules)

    @property
    def schedules(self) -> tuple[FeeSchedule, ...]:
        return self._schedules

    def select(self, exchange: str, segment: str, product: str, day: date) -> FeeSchedule:
        for schedule in self._schedules:
            if (schedule.exchange, schedule.segment, schedule.product) == (
                exchange,
                segment,
                product,
            ) and schedule.covers(day):
                return schedule
        raise BacktestError(
            ErrorCode.STALE_INPUT,
            f"no fee schedule covers {exchange} {segment} {product} on {day.isoformat()}; "
            "refusing to assume zero charges",
            exchange=exchange,
            segment=segment,
            product=product,
            date=day.isoformat(),
        )

    def to_list(self) -> list[dict[str, Any]]:
        return [schedule.to_dict() for schedule in self._schedules]


class CostModel(Protocol):
    """The port the simulator charges fills through.

    The tax and cost engine can replace the fixture implementation by providing an
    object with these two methods.
    """

    def charges(
        self, instrument: Instrument, side: Side, notional_e4: int, day: date
    ) -> ChargeBreakdown: ...

    def describe(self) -> dict[str, Any]: ...


class ScheduleCostModel:
    """Charges from the dataset's effective-dated fee schedules."""

    def __init__(self, book: FeeScheduleBook, product: str = "DELIVERY") -> None:
        self._book = book
        self._product = product
        self.used: dict[str, FeeSchedule] = {}

    def charges(
        self, instrument: Instrument, side: Side, notional_e4: int, day: date
    ) -> ChargeBreakdown:
        schedule = self._book.select(instrument.exchange, instrument.segment, self._product, day)
        self.used.setdefault(schedule.schedule_id, schedule)
        return schedule.charges(side, notional_e4)

    def describe(self) -> dict[str, Any]:
        return {"model": "fee_schedule", "product": self._product}


class ZeroCostModel:
    """No charges at all. Results are labelled as such; it exists to measure cost drag."""

    def charges(
        self, instrument: Instrument, side: Side, notional_e4: int, day: date
    ) -> ChargeBreakdown:
        return ChargeBreakdown(schedule_id=ZERO_SCHEDULE_ID)

    def describe(self) -> dict[str, Any]:
        return {"model": "zero"}
