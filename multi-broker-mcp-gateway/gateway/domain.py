"""Version-one contracts shared by the MCP service and provider adapters."""

from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
    model_validator,
)

AccountRef = Annotated[
    str, StringConstraints(pattern=r"^(zerodha|upstox|groww|dhan):[a-z0-9][a-z0-9_-]{0,31}$")
]
Instrument = Annotated[
    str, StringConstraints(pattern=r"^im1:(NSE|BSE):CASH:EQ:sym-[A-Z0-9&._-]{1,32}:::$")
]
Money = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,16}(\.[0-9]{1,18})?$")]
Price = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,16}(\.[0-9]{1,18})?$")]
Instant = Annotated[AwareDatetime, AfterValidator(lambda t: t.astimezone(UTC))]
Mode = Literal["fixture", "live_read_only"]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, revalidate_instances="always"
    )


class View(StrEnum):
    HOLDINGS = "holdings"
    FUNDS = "funds"
    QUOTES = "quotes"
    POSITIONS = "positions"


class Code(StrEnum):
    INVALID = "INVALID_INPUT"
    DENIED = "PERMISSION_DENIED"
    UNSUPPORTED = "UNSUPPORTED_CAPABILITY"
    STALE = "STALE_INPUT"
    UNAVAILABLE = "SOURCE_UNAVAILABLE"
    TIMEOUT = "SOURCE_TIMEOUT"
    BAD_SOURCE = "INVALID_SOURCE"
    RATE = "RATE_LIMITED"


class Fault(Exception):
    def __init__(self, code: Code):
        self.code = code
        super().__init__(code.value)


class ToolCapability(Contract):
    schema_version: Literal["capability/v1"] = "capability/v1"
    view: View

    @property
    def name(self) -> str:
        return f"get_{self.view.value}"


TOOLS = {cap.name: cap for cap in (ToolCapability(view=v) for v in View)}


class PortfolioQuery(Contract):
    schema_version: Literal["query/v1"] = "query/v1"
    accounts: list[AccountRef] = Field(min_length=1, max_length=8)
    max_age_seconds: int | None = Field(default=None, ge=0, le=86400, strict=True)

    @field_validator("accounts")
    @classmethod
    def distinct(cls, refs):
        if len(refs) != len(set(refs)):
            raise ValueError("duplicate account")
        return refs


class ConsentGrant(Contract):
    schema_version: Literal["consent/v1"]
    id: str = Field(pattern=r"^grant-[a-z0-9-]+$")
    principal: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    account: AccountRef
    views: frozenset[View] = Field(min_length=1)
    starts_at: Instant
    expires_at: Instant
    revoked: bool = Field(strict=True)

    @model_validator(mode="after")
    def valid_interval(self):
        if self.expires_at <= self.starts_at:
            raise ValueError("empty grant interval")
        return self

    def permits(self, principal: str, view: View, now: datetime) -> bool:
        return (
            self.principal == principal
            and not self.revoked
            and view in self.views
            and self.starts_at <= now < self.expires_at
        )


class Holding(Contract):
    instrument: Instrument
    quantity_shares: int | None = Field(ge=0, strict=True)
    average_price_inr: Price | None


class Position(Contract):
    instrument: Instrument
    net_shares: int | None = Field(strict=True)


class Quote(Contract):
    instrument: Instrument
    last_price_inr: Price | None


class Funds(Contract):
    available_cash_inr: Money | None


ROW_TYPES = {
    View.HOLDINGS: Holding,
    View.FUNDS: Funds,
    View.POSITIONS: Position,
    View.QUOTES: Quote,
}
Row = Holding | Position | Quote | Funds


class Snapshot(Contract):
    schema_version: Literal["snapshot/v1"]
    account: AccountRef
    view: View
    as_of: Instant | None
    observed_at: Instant
    rows: list[Row] = Field(max_length=1000)

    @model_validator(mode="after")
    def valid_rows(self):
        if self.as_of and self.as_of > self.observed_at:
            raise ValueError("inverted source times")
        if any(type(row) is not ROW_TYPES[self.view] for row in self.rows):
            raise ValueError("unexpected row type")
        return self


class BrokerResult(Contract):
    schema_version: Literal["broker-result/v1"] = "broker-result/v1"
    source: str
    scope: AccountRef
    view: View
    mode: Mode
    as_of: Instant | None = None
    observed_at: Instant | None = None
    ingested_at: Instant
    partial: bool
    error: Code | None = None
    rows: list[Row]

    @computed_field
    @property
    def effective_date(self) -> date | None:
        """Indian calendar date of the source snapshot when available."""
        return (
            self.as_of.astimezone(timezone(timedelta(hours=5, minutes=30))).date()
            if self.as_of
            else None
        )


class Response(Contract):
    schema_version: Literal["response/v1"] = "response/v1"
    correlation_id: str
    partial: bool
    results: list[BrokerResult]
