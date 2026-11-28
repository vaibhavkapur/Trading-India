"""The planner contract.

A planner turns a request into an ``IntentDraft``, optionally asking for
read-only tool calls on the way. It returns data and nothing else: it holds
no client, no credential and no reference to the gateway. Whatever it
returns is validated, grounded and bounded by the orchestrator.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from atp_india.domain.models import IntentDraft, Selections, ToolRequest, ToolResult, ToolSpec

PlannerStep = ToolRequest | IntentDraft


@dataclass(frozen=True)
class PlannerContext:
    text: str
    selections: Selections
    tools: tuple[ToolSpec, ...]
    observations: tuple[ToolResult, ...]  # results of this planner's own earlier requests


class Planner(Protocol):
    @property
    def name(self) -> str: ...

    def next_step(self, ctx: PlannerContext) -> PlannerStep:
        """Return a tool request, or the final draft.

        Raise ``PlannerOutputError`` when no valid step can be produced.
        """
        ...
