"""Errors the agent raises. Each carries a stable machine-readable code."""

from __future__ import annotations

from typing import Any


class AgentError(Exception):
    """Base class. ``code`` is stable; ``message`` is safe to show a user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class ConfigError(AgentError):
    """Configuration that must not be started with."""

    def __init__(self, message: str) -> None:
        super().__init__("CONFIG_INVALID", message)


class ToolRefused(AgentError):
    """A tool request that the gateway will not perform: not on the read-only
    allowlist, or with arguments outside the tool's schema."""


class ToolUnavailable(AgentError):
    """An allowed tool whose data source failed or returned unusable data."""


class PlannerOutputError(AgentError):
    """Planner output that does not fit the structured-output contract."""

    def __init__(self, message: str) -> None:
        super().__init__("PLANNER_OUTPUT_INVALID", message)


class TransportBlocked(AgentError):
    """An HTTP request outside an adapter's allowlist, stopped before it was sent."""

    def __init__(self, method: str, path: str) -> None:
        super().__init__("TRANSPORT_BLOCKED", f"{method} {path} is not on this client's allowlist")


class GateError(AgentError):
    """The policy gate answered with an error envelope."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(code, message)
        self.status = status
        self.details = details or {}


class GateUnavailable(AgentError):
    """The policy gate could not be reached or gave an unreadable answer.

    The agent cannot audit or register anything without the gate, so the
    request fails; nothing is queued or retried behind the user's back.
    """

    def __init__(self, message: str) -> None:
        super().__init__("GATE_UNAVAILABLE", message)
