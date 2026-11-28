"""The tool gateway: the only way a planner's tool request becomes a call.

There is no generic dispatch here. Each tool name maps to one read-only
method with a strict argument schema. A name that is not in the table, or an
argument outside the schema, is refused before anything is called.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from atp_india.domain.hashing import CanonicalisationError, canonical_json, digest
from atp_india.domain.models import INSTRUMENT_KEY_PATTERN, BrokerEnvelope, ToolResult, ToolSpec
from atp_india.errors import ToolRefused, ToolUnavailable
from atp_india.ports import BrokerReadTools


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class NoArgs(_Args):
    pass


class SearchArgs(_Args):
    query: Annotated[str, Field(min_length=1, max_length=64)]
    exchange: Annotated[str, Field(pattern=r"^[A-Za-z]{2,8}$")] | None = None


class QuoteArgs(_Args):
    instrument_key: Annotated[str, Field(pattern=INSTRUMENT_KEY_PATTERN)]


@dataclass(frozen=True)
class _Tool:
    description: str
    args: type[_Args]
    call: Callable[[BrokerReadTools, Any], BrokerEnvelope]


_TOOLS: dict[str, _Tool] = {
    "search_instruments": _Tool(
        "Search the instrument master by key, symbol or name. Returns records and how each matched.",
        SearchArgs,
        lambda broker, a: broker.search_instruments(a.query, a.exchange),
    ),
    "get_quote": _Tool(
        "Top-of-book quote for one instrument key, with exchange and receive timestamps.",
        QuoteArgs,
        lambda broker, a: broker.get_quote(a.instrument_key),
    ),
    "get_funds": _Tool(
        "Cash, blocked and available funds for the account.", NoArgs, lambda broker, _: broker.get_funds()
    ),
    "get_holdings": _Tool(
        "Delivery holdings for the account, by ISIN.", NoArgs, lambda broker, _: broker.get_holdings()
    ),
    "get_positions": _Tool(
        "Today's positions for the account.", NoArgs, lambda broker, _: broker.get_positions()
    ),
    "get_orders": _Tool(
        "Today's orders for the account, with status.", NoArgs, lambda broker, _: broker.get_orders()
    ),
}

TOOL_NAMES: frozenset[str] = frozenset(_TOOLS)


class ToolGateway:
    """Allowlisted, read-only tools over a ``BrokerReadTools`` port."""

    def __init__(self, broker: BrokerReadTools) -> None:
        self._broker = broker

    @staticmethod
    def specs() -> list[ToolSpec]:
        return [
            ToolSpec(name=name, description=tool.description, parameters=tool.args.model_json_schema())
            for name, tool in _TOOLS.items()
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        tool = _TOOLS.get(name) if isinstance(name, str) else None
        if tool is None:
            raise ToolRefused("TOOL_NOT_ALLOWED", "that tool is not on the read-only allowlist")
        try:
            args = tool.args.model_validate(arguments)
        except ValidationError as exc:
            fields = sorted({".".join(str(p) for p in e["loc"]) or "arguments" for e in exc.errors()})
            raise ToolRefused(
                "TOOL_ARGUMENTS_INVALID", f"arguments do not fit the schema of {name}: {fields}"
            ) from exc
        envelope = tool.call(self._broker, args)
        try:
            result_digest = digest(canonical_json(envelope.data))
        except CanonicalisationError as exc:
            raise ToolUnavailable(
                "TOOL_DATA_INVALID", f"{name} returned data that is not exact: {exc}"
            ) from exc
        return ToolResult(
            tool=name,
            arguments=args.model_dump(exclude_none=True),
            as_of=envelope.as_of,
            scope=envelope.scope,
            partial=envelope.partial,
            source=envelope.source,
            data=envelope.data,
            result_digest=result_digest,
        )


Requester = Literal["planner", "orchestrator"]
