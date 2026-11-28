"""Scenario and evaluation suite. Importing ``cases`` registers every case."""

from atp_india.evals import cases as _cases  # noqa: F401 - registers the cases
from atp_india.evals.framework import CASES, REQUIREMENTS, Case, run_case

__all__ = ["CASES", "REQUIREMENTS", "Case", "run_case"]
