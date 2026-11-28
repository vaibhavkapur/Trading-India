"""The plan's six required scenarios and the milestone-5 evaluation suite.

Each case in ``atp_india.evals`` runs the agent against a real policy-gate
process. They are the same cases ``make eval`` reports on; here each one is a
pytest test, so a failing check fails the build.
"""

from __future__ import annotations

import pytest

from atp_india.evals import CASES, REQUIREMENTS, Case, run_case
from atp_india.evals.__main__ import build_report
from atp_india.harness.gate_process import DEFAULT_BINARY

pytestmark = pytest.mark.scenario


@pytest.fixture(scope="module", autouse=True)
def gate_binary() -> None:
    if not DEFAULT_BINARY.is_file():
        pytest.fail(f"{DEFAULT_BINARY} is missing; run `make build`")


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_scenario(case: Case) -> None:
    result = run_case(case)
    assert result["passed"], result["error"]
    assert result["checks"], "a scenario that checks nothing proves nothing"
    assert all(check["passed"] for check in result["checks"])


def test_every_required_scenario_has_cases() -> None:
    covered = {key for c in CASES for key in c.requirements}
    assert covered == set(REQUIREMENTS)
    for key in ("S1", "S2", "S3", "S4", "S5", "S6"):
        assert sum(key in c.requirements for c in CASES) >= 3, key
    for key in ("M5-INJECTION", "M5-STALE", "M5-REPLAY"):
        assert sum(key in c.requirements for c in CASES) >= 4, key
    assert len({c.id for c in CASES}) == len(CASES)


def test_a_failing_check_fails_its_case_and_its_requirement() -> None:
    """The harness itself: a case cannot pass by raising, crashing or checking nothing useful."""
    from atp_india.evals.framework import Checks
    from atp_india.harness.world import World

    def wrong(w: World, c: Checks) -> None:
        c.that(True, "a true thing")
        c.equal(len(w.owner.proposals()), 1, "a proposal exists")  # none does

    def crash(w: World, c: Checks) -> None:
        raise RuntimeError("boom")

    def lenient(w: World, c: Checks) -> None:
        c.gate_refuses(lambda: w.owner.proposals(), "APPROVAL_CONSUMED", "listing proposals")  # it succeeds

    failed = run_case(Case("x.wrong", ("S1",), "wrong", wrong))
    assert failed["passed"] is False
    assert [k["passed"] for k in failed["checks"]] == [True, False]
    assert "a proposal exists" in failed["error"]

    crashed = run_case(Case("x.crash", ("S2",), "crash", crash))
    assert crashed["passed"] is False
    assert "RuntimeError" in crashed["error"]

    not_refused = run_case(Case("x.lenient", ("S5",), "lenient", lenient))
    assert not_refused["passed"] is False

    report = build_report([failed, crashed, not_refused])
    assert report["summary"] == {"cases": 3, "passed": 0, "failed": 3, "checks": 3}
    assert report["requirements"]["S1"]["satisfied"] is False
    assert report["requirements"]["S6"]["satisfied"] is False  # no cases at all is not "satisfied"
