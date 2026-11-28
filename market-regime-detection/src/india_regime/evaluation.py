"""Retrospective diagnostics. Evaluation labels and later prices never enter fitting."""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from itertools import groupby
from statistics import fmean

from .contracts import STATES

LABELS = (*STATES, "unknown")


def state_metrics(labels):
    transitions = {a: dict.fromkeys(LABELS, 0) for a in LABELS}
    for a, b in zip(labels, labels[1:]):
        transitions[a][b] += 1
    runs = defaultdict(list)
    for label, group in groupby(labels):
        runs[label].append(sum(1 for _ in group))
    pairs = len(labels) - 1
    changes = sum(transitions[a][b] for a in LABELS for b in LABELS if a != b)
    return {
        "sessions": len(labels),
        "label_counts": dict(Counter(labels)),
        "transition_counts": transitions,
        "switch_rate": changes / pairs if pairs > 0 else None,
        "mean_run_sessions": {s: fmean(runs[s]) if runs[s] else None for s in LABELS},
    }


def paper_strategy(calendar, bars, rows, label_key):
    # Each signal controls only the next scheduled session's open-to-close exposure.
    pnl = {cost: Decimal(1) for cost in (0, 5, 10)}
    used = active = missing = 0
    for prior, session in zip(rows, calendar[1:]):
        bar = bars.get(session)
        if not bar or bar.index_open is None or bar.index_close is None:
            missing += 1
            continue
        used += 1
        if label_key is not None and prior[label_key] != "bull":
            continue
        active += 1
        with localcontext() as ctx:
            ctx.prec = 34
            gross = Decimal(bar.index_close) / bar.index_open
            for cost in pnl:
                fee = Decimal(cost) / 10000
                pnl[cost] *= gross * (1 - fee) / (1 + fee)
    return {
        "marked_sessions": used,
        "missing_marks": missing,
        "exposed_sessions": active,
        "compounded_return_by_one_way_bps": {
            str(k): str(v - 1) if used else None for k, v in pnl.items()
        },
    }


def evaluate(panel, estimates, first, truth):
    # Shift the panel and signal slice together to keep all methods on the same dates.
    holdout = estimates[first:]
    labels = [r["label"] for r in holdout]
    baseline = [r["baseline"] for r in holdout]
    middle = len(labels) // 2
    calendar = panel.calendar[first:]
    result = {
        "holdout_sessions": len(holdout),
        "model": state_metrics(labels),
        "threshold": state_metrics(baseline),
        "temporal_stability": [state_metrics(labels[:middle]), state_metrics(labels[middle:])],
        "paper": {
            "model": paper_strategy(calendar, panel.bars, holdout, "label"),
            "threshold": paper_strategy(calendar, panel.bars, holdout, "baseline"),
            "always_exposed": paper_strategy(calendar, panel.bars, holdout, None),
        },
    }
    if truth is not None:
        expected = [truth[r["session"]] for r in holdout]

        def recovery(actual):
            hits = sum(a == b for a, b in zip(actual, expected))
            return {
                "correct": hits,
                "accuracy_including_unknown": hits / len(expected) if expected else None,
                "recall": {
                    s: sum(a == b == s for a, b in zip(actual, expected)) / expected.count(s)
                    if s in expected
                    else None
                    for s in STATES
                },
            }

        result["fixture_recovery"] = {"model": recovery(labels), "threshold": recovery(baseline)}
    return result
