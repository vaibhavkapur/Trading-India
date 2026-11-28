"""Load the versioned local broker contract. Only normalized fields cross the adapter."""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from .domain import (
    ROW_TYPES,
    AccountRef,
    Code,
    ConsentGrant,
    Contract,
    Fault,
    Instant,
    Snapshot,
    View,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "portfolio-v1.json"


class FixtureAccount(Contract):
    ref: AccountRef
    as_of: Instant
    observed_at: Instant
    datasets: dict[View, list[dict]]


class Bundle(Contract):
    schema_version: Literal["fixture/v1"]
    now: Instant
    accounts: list[FixtureAccount] = Field(min_length=1)
    grants: list[ConsentGrant]


class FixtureProvider:
    def __init__(self, record: FixtureAccount):
        self.record = record
        self.source = "fixture." + record.ref.split(":")[0]

    async def read(self, account: str, view: View) -> Snapshot:
        await asyncio.sleep(0)
        if account != self.record.ref:
            raise Fault(Code.DENIED)
        if view not in self.record.datasets:
            raise Fault(Code.UNSUPPORTED)
        model = ROW_TYPES[view]
        rows = self.record.datasets[view]
        try:
            # Ignore upstream free text, private fields and tool descriptors.
            return Snapshot(
                schema_version="snapshot/v1",
                account=account,
                view=view,
                as_of=self.record.as_of,
                observed_at=self.record.observed_at,
                rows=[
                    model.model_validate({k: raw[k] for k in model.model_fields if k in raw})
                    for raw in rows
                ],
            )
        except ValidationError:
            raise Fault(Code.BAD_SOURCE) from None


def load_fixture():
    try:
        bundle = Bundle.model_validate_json(FIXTURE.read_bytes())
        providers = {a.ref: FixtureProvider(a) for a in bundle.accounts}
        if len(providers) != len(bundle.accounts) or any(
            g.account not in providers for g in bundle.grants
        ):
            raise ValueError("inconsistent account registry")
        if len({g.id for g in bundle.grants}) != len(bundle.grants):
            raise ValueError("duplicate consent")
        return bundle, providers
    except (OSError, ValueError):
        raise Fault(Code.INVALID) from None


def fixture_clock(bundle: Bundle):
    def now() -> datetime:
        return bundle.now

    return now
