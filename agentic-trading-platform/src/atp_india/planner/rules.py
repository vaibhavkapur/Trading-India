"""The default planner: deterministic, offline, no model.

It reads the request with ``domain.parsing`` and uses the read-only search
tool to find out which of the user's words name an instrument. It never
fills a gap: a field the request does not state is left empty, and the
orchestrator turns the gap into a question.
"""

from __future__ import annotations

from atp_india.domain.models import IntentDraft, ToolRequest
from atp_india.domain.parsing import Reading, parse
from atp_india.planner.base import PlannerContext, PlannerStep

_EXACT = {"EXACT_KEY", "EXACT_SYMBOL"}


def _one[T](values: tuple[T, ...] | frozenset[T]) -> T | None:
    return next(iter(values)) if len(values) == 1 else None


class RuleBasedPlanner:
    name = "rule-based-v1"

    def next_step(self, ctx: PlannerContext) -> PlannerStep:
        reading = parse(ctx.text)
        side = _one(reading.sides)
        action = side if side and not reading.negated else "NONE"

        # An explicit EXCHANGE:SYMBOL key, or a selection, needs no search.
        queries: tuple[str, ...] = ()
        if not reading.instrument_keys and not ctx.selections.instrument_key:
            queries = reading.candidates
        if len(ctx.observations) < len(queries):
            return ToolRequest(tool="search_instruments", arguments={"query": queries[len(ctx.observations)]})

        symbol_query, note = self._symbol(reading, queries, ctx)
        return IntentDraft(
            action=action,  # type: ignore[arg-type]
            symbol_query=symbol_query,
            exchange=_one(reading.exchanges),  # type: ignore[arg-type]
            quantity=_one(reading.quantities),
            amount_paise=_one(reading.amounts_paise),
            product=_one(reading.products),  # type: ignore[arg-type]
            limit_price_paise=_one(reading.limit_prices_paise),
            rationale=note,
        )

    @staticmethod
    def _symbol(reading: Reading, queries: tuple[str, ...], ctx: PlannerContext) -> tuple[str | None, str]:
        if len(reading.instrument_keys) == 1:
            return reading.instrument_keys[0], "the request gives an instrument key"
        if reading.instrument_keys or ctx.selections.instrument_key or not queries:
            return None, "no instrument name was read from the request"

        exact: list[str] = []
        loose: list[str] = []
        for query, observation in zip(queries, ctx.observations, strict=False):
            rows = observation.data if isinstance(observation.data, list) else []
            kinds = {row.get("match_type") for row in rows if isinstance(row, dict)}
            if kinds & _EXACT:
                exact.append(query)
            elif kinds:
                loose.append(query)
        if len(exact) == 1:
            return exact[0], "one phrase in the request is an exact symbol"
        if exact:
            return None, "more than one phrase in the request is an exact symbol"
        if loose:
            return loose[0], "no exact symbol; the closest phrase is offered for confirmation"
        return queries[0], "no phrase in the request matched the instrument master"
