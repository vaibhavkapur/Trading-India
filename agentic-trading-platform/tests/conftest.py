from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator

import pytest

from atp_india.agent import Agent
from atp_india.domain.models import AgentOutcome, IntentRequest, Selections
from atp_india.harness.gate_process import DEFAULT_BINARY
from atp_india.harness.world import World
from atp_india.planner.base import Planner
from atp_india.planner.rules import RuleBasedPlanner
from fakes import FakeBroker, FakeGate


@pytest.fixture
def broker() -> FakeBroker:
    return FakeBroker()


@pytest.fixture
def gate() -> FakeGate:
    return FakeGate()


Ask = Callable[..., AgentOutcome]


@pytest.fixture
def ask(broker: FakeBroker, gate: FakeGate) -> Ask:
    """Run one request through an agent wired to the in-memory fakes."""
    counter = itertools.count(1)

    def run(
        text: str,
        *,
        planner: Planner | None = None,
        instrument_key: str | None = None,
        product: str | None = None,
        supersedes: str | None = None,
        **options: object,
    ) -> AgentOutcome:
        agent = Agent(
            planner or RuleBasedPlanner(),
            broker,
            gate,
            agent_id="atp-agent",
            new_id=lambda: f"{next(counter):04d}",
            **options,  # type: ignore[arg-type]
        )
        request = IntentRequest(
            text=text,
            selections=Selections.model_validate({"instrument_key": instrument_key, "product": product}),
            supersedes=supersedes,
        )
        return agent.handle(request)

    return run


@pytest.fixture
def world() -> Iterator[World]:
    """A real policy-gate process with throwaway state."""
    if not DEFAULT_BINARY.is_file():
        # A missing binary is a failure, not a skip: these tests must not pass by not running.
        pytest.fail(f"{DEFAULT_BINARY} is missing; run `make build`")
    with World() as w:
        yield w
