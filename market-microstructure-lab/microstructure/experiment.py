"""Deterministic generator and paired sampling experiment, with a separately timed replay."""

import hashlib
import json
import platform
import random
import statistics
from time import perf_counter_ns

from .analysis import analyze, ratio
from .contracts import MAX_EVENTS, VERSION, integer

START_US = 1_795_751_100_000_000  # Synthetic session on 2026-11-27 IST


def fixture(count, seed):
    integer(count, "count", 1, MAX_EVENTS)
    integer(seed, "seed", 0, 2**32 - 1)
    rng = random.Random(seed)
    window = {
        "id": f"run-{seed}-{count}",
        "start_us": START_US,
        "end_us": START_US + count * 10_000,
        "effective_date": "2026-11-27",
        "venue": "NSE",
        "instrument": "SYNTH-EQ",
        "source": "synthetic-events",
        "mode": "fixture",
        "granularity": "event",
        "max_levels": 2,
        "provides_sizes": True,
        "imbalance_levels": 2,
        "tick_paise": 5,
        "stale_us": 100_000,
        "silence_us": 50_000,
    }
    snapshots = []
    bid = 10_000
    for index in range(count):
        bid = max(100, bid + rng.choice((-5, 0, 5)))
        ask = bid + rng.choice((5, 10, 15))
        source_us = START_US + index * 10_000
        snapshots.append(
            {
                "id": f"q-{index}",
                "receive_us": source_us + rng.randrange(100, 1000),
                "source_us": source_us,
                "sequence": index + 1,
                "session": "continuous",
                "bids": [
                    {"price_paise": bid - i * 5, "shares": rng.randint(1, 500)} for i in range(2)
                ],
                "asks": [
                    {"price_paise": ask + i * 5, "shares": rng.randint(1, 500)} for i in range(2)
                ],
            }
        )
    return {"schema_version": VERSION, "window": window, "snapshots": snapshots}


def digest(document):
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def event_time_response(features):
    """Match the generator's unique source times at exact horizons within one synthetic window."""
    midpoint = {
        row["source_us"]: row["mid_milli_inr"]
        for row in features
        if row["source_us"] is not None and row["mid_milli_inr"] is not None
    }
    curve = []
    for horizon_us in (10_000, 50_000, 250_000):
        total = 0
        pairs = 0
        for row in features:
            imbalance = row["imbalance_ppm"]
            now = row["source_us"]
            if not imbalance or now not in midpoint:
                continue
            future = midpoint.get(now + horizon_us)
            if future is not None:
                move = future - midpoint[now]
                total += move if imbalance > 0 else -move
                pairs += 1
        curve.append(
            {
                "horizon_us": horizon_us,
                "pairs": pairs,
                "mean_signed_move_milli_inr": ratio(total, pairs),
            }
        )
    return curve


def experiment(count, seed, stride=5):
    integer(stride, "stride", 1, MAX_EVENTS)
    full = fixture(count, seed)
    control = analyze(full)
    sampled = {
        **full,
        "window": {
            **full["window"],
            "id": full["window"]["id"] + f"-stride-{stride}",
            "source": "synthetic-sampler",
            "granularity": "sampled",
        },
        "snapshots": full["snapshots"][::stride],
    }
    return {
        "schema_version": VERSION,
        "seed": seed,
        "stride": stride,
        "workload_sha256": digest(full),
        "event_window": full["window"],
        "sampled_window": sampled["window"],
        "all_updates": control["summary"],
        "event_time_response": event_time_response(control["features"]),
        "sampled": analyze(sampled)["summary"],
        "interpretation": "The sampler retains every Nth snapshot over the same interval. Compare counts and snapshot-weighted means against the complete synthetic input.",
    }


def benchmark(count, seed, runs=3):
    integer(runs, "runs", 1, 20)
    data = fixture(count, seed)
    analyze(data)
    durations = []
    for _ in range(runs):
        start = perf_counter_ns()
        report = analyze(data)
        durations.append(perf_counter_ns() - start)
        del report
    return {
        "schema_version": VERSION,
        "seed": seed,
        "snapshots_per_run": count,
        "runs": runs,
        "workload_sha256": digest(data),
        "elapsed_ns": durations,
        "median_snapshots_per_second": round(
            count * 1_000_000_000 / statistics.median(durations), 1
        ),
        "python": platform.python_version(),
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "scope": "One warmup, then validate snapshots, compute features, summarize and materialize report in memory. Excludes fixture generation, disk and JSON encoding.",
    }
