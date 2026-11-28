#!/usr/bin/env python3
"""Check that the tests can fail: ``make mutation-check``.

A scenario test that passes proves little unless it would fail when the behaviour it
guards is broken. This script breaks the simulator in one specific way at a time, in a
scratch copy of ``src``, and runs the tests against the copy. Every mutant must be
caught ("killed") by at least one test; a survivor means a required behaviour is not
actually asserted.

It first runs the tests against an unmodified copy, which must pass, so that a failure
later can only come from the mutation. The real source tree is never touched.

Exit status: 0 if the control passed and every mutant was killed, otherwise 3.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "equity_backtest"
TESTS = (
    "tests/scenarios",
    "tests/unit",
    "tests/contract",
    "tests/integration/test_golden_fixture.py",
    "tests/integration/test_walk_forward.py",
)

# (name, the behaviour it breaks, file under src/equity_backtest, exact text, replacement)
MUTANTS = (
    (
        "strategy_sees_tomorrow",
        "the strategy's view is advanced a day past the decision time",
        "services/simulator.py",
        "self._view.advance(now)",
        "self._view.advance(now + timedelta(days=1))",
    ),
    (
        "same_bar_fill_allowed",
        "a configuration with zero execution lag is accepted",
        "services/config.py",
        "if lag < 1:",
        "if lag < 0:",
    ),
    (
        "split_known_before_published",
        "price history is restated for a split before the split was published",
        "services/simulator.py",
        "if action.ex_date <= session and action.available_at <= now:",
        "if action.ex_date <= session:",
    ),
    (
        "split_leaves_share_count",
        "a split does not change the number of shares held",
        "domain/ledger.py",
        "new_qty, fraction_num = divmod(scaled, den)",
        "new_qty, fraction_num = old_qty, 0",
    ),
    (
        "holiday_is_a_session",
        "exchange holidays are treated as trading days",
        "domain/calendar.py",
        "day.weekday() not in WEEKEND and day not in self.holidays",
        "day.weekday() not in WEEKEND",
    ),
    (
        "gst_not_charged",
        "GST is left out of the charges on a fill",
        "domain/costs.py",
        "gst_base = sum(amounts[name] for name in self.gst_base)",
        "gst_base = 0",
    ),
    (
        "slippage_in_our_favour",
        "slippage moves a buy price down instead of up",
        "domain/execution.py",
        "exact = Fraction(reference_e4) + move",
        "exact = Fraction(reference_e4) - move",
    ),
    (
        "volume_cap_ignored",
        "an order may take a whole session's volume whatever the cap says",
        "domain/execution.py",
        "return allowed.numerator // allowed.denominator",
        "return volume",
    ),
    (
        "delisting_pays_nothing",
        "a delisted holding with a known terminal value is removed for no proceeds",
        "domain/ledger.py",
        "proceeds = qty * terminal_value_e4",
        "proceeds = 0",
    ),
    (
        "delisting_not_recorded",
        "a delisting is applied but left out of the run's delisting records",
        "services/simulator.py",
        "self._delistings.append(outcome)",
        "pass",
    ),
    (
        "slippage_not_seeded",
        "the slippage jitter is drawn from the clock instead of the run's seed",
        "services/simulator.py",
        'derive_rng(config.seed, "execution.slippage")',
        'derive_rng(time.perf_counter_ns(), "execution.slippage")',
    ),
    (
        "training_sees_later_corrections",
        "a truncated dataset keeps corrections published after its cut-off",
        "domain/dataset.py",
        "and (cutoff is None or bar.available_at < cutoff)",
        "and True",
    ),
)


def run_tests(source: Path, scratch: Path) -> tuple[bool, str]:
    """Run the tests against ``source``. Returns (passed, the first failing test)."""
    completed = subprocess.run(  # noqa: S603 - fixed arguments, our own interpreter
        [
            sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider",
            "-o", f"pythonpath={source} tests",
            f"--basetemp={scratch / 'tmp'}",
            *TESTS,
        ],
        cwd=ROOT, capture_output=True, text=True,
    )  # fmt: skip
    found = re.search(r"^(?:FAILED|ERROR) (\S+)", completed.stdout, flags=re.MULTILINE)
    return completed.returncode == 0, found.group(1) if found else ""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", nargs="+", help="run only the named mutants")
    parser.add_argument("--out", help="also write the JSON result to this file")
    args = parser.parse_args(argv)
    scratch = ROOT / ".pytest_tmp" / "mutants"
    shutil.rmtree(scratch, ignore_errors=True)
    source = scratch / "src"
    shutil.copytree(ROOT / "src", source, ignore=shutil.ignore_patterns("__pycache__"))

    control_passed, first_failure = run_tests(source, scratch)
    results = []
    if control_passed:
        for name, breaks, relative, old, new in MUTANTS:
            if args.only and name not in args.only:
                continue
            path = source / PACKAGE / relative
            original = path.read_text(encoding="utf-8")
            if original.count(old) != 1:
                results.append(
                    {"mutant": name, "breaks": breaks, "killed": False,
                     "error": f"expected the text exactly once in {relative}, "
                              f"found it {original.count(old)} times"}
                )  # fmt: skip
                continue
            path.write_text(original.replace(old, new), encoding="utf-8")
            try:
                passed, killer = run_tests(source, scratch)
            finally:
                path.write_text(original, encoding="utf-8")
            results.append(
                {"mutant": name, "breaks": breaks, "killed": not passed, "killed_by": killer}
            )
            sys.stderr.write(f"{'killed  ' if not passed else 'SURVIVED'}  {name}  {killer}\n")
    shutil.rmtree(scratch, ignore_errors=True)

    survivors = [item["mutant"] for item in results if not item["killed"]]
    document = {
        "kind": "mutation_check",
        "control_passed": control_passed,
        "control_first_failure": first_failure if not control_passed else None,
        "mutants": len(results),
        "killed": len(results) - len(survivors),
        "survivors": survivors,
        "results": results,
    }
    text = json.dumps(document, indent=2) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0 if control_passed and results and not survivors else 3


if __name__ == "__main__":
    sys.exit(main())
