"""Demo, evaluation and test support. Not part of the agent.

This package starts a throwaway policy gate and plays the two roles the agent
is not: the account owner who approves and executes, and the fixture operator
who moves the clock and injects faults. Nothing under ``atp_india.api`` or
``atp_india.agent`` imports it; a test asserts that.
"""
