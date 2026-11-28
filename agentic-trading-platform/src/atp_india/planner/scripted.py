"""A planner that replays a fixed script.

Used by the tests and the evaluation suite to play a planner that has been
steered off course: one that asks for order tools, invents terms, or never
finishes. It is not selectable from configuration.
"""

from __future__ import annotations

from collections.abc import Sequence

from atp_india.errors import PlannerOutputError
from atp_india.planner.base import PlannerContext, PlannerStep


class ScriptedPlanner:
    name = "scripted-test-double"

    def __init__(self, steps: Sequence[PlannerStep | Exception], repeat_last: bool = False) -> None:
        self._steps = list(steps)
        self._repeat_last = repeat_last
        self.calls = 0

    def next_step(self, ctx: PlannerContext) -> PlannerStep:
        index = self.calls
        self.calls += 1
        if index >= len(self._steps):
            if not (self._repeat_last and self._steps):
                raise PlannerOutputError("the scripted planner has no further step")
            index = len(self._steps) - 1
        step = self._steps[index]
        if isinstance(step, Exception):
            raise step
        return step
