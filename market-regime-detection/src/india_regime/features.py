"""Compute one immutable decision-time vector per scheduled fixture session."""

from __future__ import annotations

import math
from collections import deque
from datetime import timedelta
from statistics import fmean, stdev

from .contracts import FeatureVector, session_close, stamp


def trailing_features(panel, config):
    returns = deque(maxlen=config.lookback)
    previous = None
    for session in panel.calendar:
        close = session_close(session)
        cutoff = close + timedelta(minutes=5)
        bar = panel.bars.get(session)
        observed = ingested = values = None
        if bar is None or bar.ingested_at > cutoff:
            # At this cutoff an arrival tomorrow is indistinguishable from no arrival.
            status = "source_unavailable"
            bar = None
        else:
            observed, ingested = stamp(bar.observed_at), stamp(bar.ingested_at)
            if (bar.ingested_at - close).total_seconds() > config.max_lag_seconds:
                status = "stale_input"
                bar = None
            else:
                status = "warmup"
        if bar is None or bar.index_close is None:
            returns.clear()
            if bar is not None:
                status = "missing_index"
        elif previous is not None and previous.index_close is not None:
            returns.append(math.log(bar.index_close / previous.index_close))
            pairs = tuple(zip(bar.cash_closes, previous.cash_closes))
            if any(a is None or b is None for a, b in pairs):
                status = "missing_breadth"
            elif len(returns) == config.lookback:
                breadth = sum(a > b for a, b in pairs) / len(pairs)
                values = (returns[-1], stdev(returns), breadth, fmean(returns))
                status = "ready"
        yield FeatureVector(session.isoformat(), stamp(cutoff), observed, ingested, status, values)
        previous = bar


def threshold_state(feature, config):
    if feature.values is None:
        return "unknown"
    _, _, breadth, trend = feature.values
    if trend > config.trend_threshold and breadth > 0.5:
        return "bull"
    if trend < -config.trend_threshold and breadth < 0.5:
        return "bear"
    return "range"
