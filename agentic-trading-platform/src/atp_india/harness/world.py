"""One throwaway gate with an agent, an owner's console and a fixture operator."""

from __future__ import annotations

from types import TracebackType
from typing import Any

from atp_india.adapters.http import HttpPolicyGate, SandboxHttpTools
from atp_india.agent import Agent
from atp_india.domain.models import AgentOutcome, IntentRequest, Selections
from atp_india.harness.console import FixtureAdmin, HumanConsole
from atp_india.harness.gate_process import ADMIN_TOKEN, AGENT_TOKEN, APPROVER_TOKEN, GateProcess
from atp_india.planner.base import Planner
from atp_india.planner.rules import RuleBasedPlanner

AGENT_ID = "atp-agent"


class World:
    """Context manager owning a gate process and clients for every role."""

    def __init__(self, **gate_options: Any) -> None:
        self.gate_process = GateProcess(**gate_options)
        self.url = self.gate_process.url
        self.broker: SandboxHttpTools
        self.gate: HttpPolicyGate
        self.owner: HumanConsole
        self.admin: FixtureAdmin

    def __enter__(self) -> World:
        self.gate_process.start()
        self.broker = SandboxHttpTools(self.url, AGENT_TOKEN)
        self.gate = HttpPolicyGate(self.url, AGENT_TOKEN)
        self.owner = HumanConsole(self.url, APPROVER_TOKEN)
        self.admin = FixtureAdmin(self.url, ADMIN_TOKEN)
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        for client in (self.broker, self.gate, self.owner, self.admin):
            client.close()
        self.gate_process.__exit__(exc_type, exc, tb)

    def agent(self, planner: Planner | None = None, **options: Any) -> Agent:
        return Agent(planner or RuleBasedPlanner(), self.broker, self.gate, agent_id=AGENT_ID, **options)

    def ask(
        self,
        text: str,
        *,
        planner: Planner | None = None,
        instrument_key: str | None = None,
        product: str | None = None,
        supersedes: str | None = None,
    ) -> AgentOutcome:
        request = IntentRequest(
            text=text,
            selections=Selections.model_validate({"instrument_key": instrument_key, "product": product}),
            supersedes=supersedes,
        )
        return self.agent(planner).handle(request)
