"""Consumer-side fixture contract for the NSE-BSE Instrument Master Service (project 26).

That service is not implemented yet, so this project pins the small slice it needs as a versioned
fixture: cash-equity instruments with effective-dated symbols. A real adapter must satisfy the
same :class:`InstrumentResolver` behaviour, including returning candidates instead of guessing.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import List, Literal, Optional, Protocol

from pydantic import Field

from ..domain.errors import ErrorCode, ResearchError, require
from ..domain.models import Contract, InstrumentRef, IssuerRef
from ..services.loading import check_schema_version, read_json, validate

CONTRACT_NAME = "instrument-master.cash-equity.v1"


class IssuerRecord(Contract):
    issuer_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,79}$")
    name: str = Field(min_length=1)
    isin: Optional[str] = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


class InstrumentRecord(Contract):
    instrument_id: str
    issuer_id: str
    exchange: Literal["NSE", "BSE"]
    segment: Literal["CASH"]
    symbol: str = Field(pattern=r"^[A-Z0-9&-]{1,20}$")
    series: Optional[str] = None
    isin: Optional[str] = None
    valid_from: date
    valid_to: Optional[date] = None


class InstrumentMasterFixture(Contract):
    schema_version: Literal[1]
    contract: Literal["instrument-master.cash-equity.v1"]
    synthetic: bool
    issuers: List[IssuerRecord] = Field(min_length=1)
    instruments: List[InstrumentRecord]


class InstrumentResolver(Protocol):
    def has_issuer(self, issuer_id: str) -> bool: ...

    def resolve(self, identifier: str, on: date) -> IssuerRef: ...


class FixtureInstrumentMaster:
    def __init__(self, fixture: InstrumentMasterFixture) -> None:
        self._issuers = {i.issuer_id: i for i in fixture.issuers}
        self._instruments = fixture.instruments
        for instrument in fixture.instruments:
            if instrument.issuer_id not in self._issuers:
                raise ResearchError(
                    ErrorCode.INVALID_INPUT, f"instrument {instrument.instrument_id!r} has an unknown issuer"
                )
            if instrument.valid_to is not None and instrument.valid_to < instrument.valid_from:
                raise ResearchError(
                    ErrorCode.INVALID_INPUT,
                    f"instrument {instrument.instrument_id!r} has an inverted validity",
                )

    @classmethod
    def load(cls, path: Path) -> FixtureInstrumentMaster:
        data, _ = read_json(path, "instrument master fixture")
        check_schema_version(data, "instrument master fixture")
        if data.get("contract") != CONTRACT_NAME:
            raise ResearchError(
                ErrorCode.UNSUPPORTED_SCHEMA_VERSION,
                f"instrument master contract {data.get('contract')!r} is not supported; expected {CONTRACT_NAME!r}",
            )
        fixture = validate(InstrumentMasterFixture, data, "instrument master fixture")
        require(
            fixture.synthetic,
            ErrorCode.PERMISSION_DENIED,
            "fixture mode only loads an instrument master that declares itself synthetic",
        )
        return cls(fixture)

    def has_issuer(self, issuer_id: str) -> bool:
        return issuer_id in self._issuers

    def _active(self, on: date) -> list[InstrumentRecord]:
        return [
            i for i in self._instruments if i.valid_from <= on and (i.valid_to is None or on <= i.valid_to)
        ]

    def _issuer_ref(self, issuer_id: str, on: date) -> IssuerRef:
        issuer = self._issuers[issuer_id]
        instruments = sorted(
            (i for i in self._active(on) if i.issuer_id == issuer_id), key=lambda i: (i.exchange, i.symbol)
        )
        return IssuerRef(
            issuer_id=issuer.issuer_id,
            name=issuer.name,
            instruments=[
                InstrumentRef(
                    exchange=i.exchange, symbol=i.symbol, series=i.series, isin=i.isin or issuer.isin
                )
                for i in instruments
            ],
        )

    def resolve(self, identifier: str, on: date) -> IssuerRef:
        """Resolve an issuer id, ISIN, ``EXCHANGE:SYMBOL`` or bare symbol as of a date.

        A bare symbol that maps to more than one issuer returns the candidates as an error.
        """
        text = identifier.strip()
        if text in self._issuers:
            return self._issuer_ref(text, on)
        upper = text.upper()
        by_isin = sorted(i.issuer_id for i in self._issuers.values() if i.isin == upper)
        if len(by_isin) == 1:
            return self._issuer_ref(by_isin[0], on)
        exchange, qualified, symbol = upper.rpartition(":")
        matches = [
            i
            for i in self._active(on)
            if i.symbol == symbol and (i.exchange == exchange if qualified else True)
        ]
        issuers = sorted({i.issuer_id for i in matches})
        if len(issuers) == 1:
            return self._issuer_ref(issuers[0], on)
        if len(issuers) > 1:
            candidates = sorted(f"{i.exchange}:{i.symbol}" for i in matches)
            raise ResearchError(
                ErrorCode.AMBIGUOUS_INSTRUMENT,
                f"{identifier!r} matches more than one issuer on {on.isoformat()}; qualify it with an exchange",
                {"candidates": candidates},
            )
        raise ResearchError(
            ErrorCode.NOT_FOUND, f"no instrument or issuer matches {identifier!r} on {on.isoformat()}"
        )
