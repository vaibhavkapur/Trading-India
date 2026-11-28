"""The two things the agent can reach, as narrow interfaces.

``BrokerReadTools`` has no method that writes. ``PolicyGate`` has no method
that approves or executes. An agent built on these ports has nothing to call
that could place an order, whatever a planner asks for.
"""

from __future__ import annotations

from typing import Any, Protocol

from atp_india.domain.models import BrokerEnvelope, GateTime, OrderProposal, ProposalView


class BrokerReadTools(Protocol):
    """Read-only market and portfolio data."""

    def search_instruments(self, query: str, exchange: str | None) -> BrokerEnvelope: ...
    def get_quote(self, instrument_key: str) -> BrokerEnvelope: ...
    def get_funds(self) -> BrokerEnvelope: ...
    def get_holdings(self) -> BrokerEnvelope: ...
    def get_positions(self) -> BrokerEnvelope: ...
    def get_orders(self) -> BrokerEnvelope: ...


class PolicyGate(Protocol):
    """What the agent may ask of the policy gate."""

    def time(self) -> GateTime:
        """The gate's clock and the account this credential acts for."""
        ...

    def register(self, proposal: OrderProposal) -> ProposalView:
        """Submit a sealed proposal for deterministic evaluation."""
        ...

    def append_event(
        self, correlation_id: str, event_type: str, payload: dict[str, Any], proposal_id: str = ""
    ) -> None:
        """Record an ``agent.*`` event in the gate's audit log."""
        ...
