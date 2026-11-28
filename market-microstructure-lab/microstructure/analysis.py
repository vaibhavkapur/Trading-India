"""One bounded, capture-ordered replay for one source, instrument and window."""

from collections import Counter
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Optional

from .contracts import (
    MAX_EVENTS,
    VERSION,
    DepthSnapshot,
    ObservationWindow,
    fields,
    require,
)
from .contracts import (
    QualityFlag as Flag,
)

ASSUMPTIONS = {
    "sampling": "Statistics weight each eligible received snapshot equally. Rapid changes can be missed or overrepresented. A sampled stream cannot identify the underlying update rate.",
    "depth": "Only displayed levels are observed. Missing levels and quantities are unknown. Aggregate snapshots cannot reveal exchange queue position or hidden liquidity.",
    "clock": "Window membership and arrival gaps use the local receive clock. Source time is optional. Clock offsets, batching and jitter affect apparent age; it is not exchange latency.",
    "rate": "Rates divide continuous-session arrivals by the full configured wall-clock window, including silence and interruptions. Coverage outside the capture is unknown.",
    "session": "Session labels and the effective-dated analysis window come from the input. No exchange holiday or auction calendar is inferred.",
    "rounding": "Integer midpoint units are INR thousandths. Imbalance uses signed parts per million, rounded half-even. Summary ratios use six decimal places.",
}


def ratio(numerator, denominator):
    if not denominator:
        return None
    return str(
        (Decimal(numerator) / denominator).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    )


@dataclass
class MicrostructureFeature:
    id: str
    snapshot_id: str
    receive_us: int
    source_us: Optional[int]
    sequence: Optional[int]
    session: str
    flags: list
    arrival_gap_us: Optional[int] = None
    source_gap_us: Optional[int] = None
    apparent_age_us: Optional[int] = None
    spread_paise: Optional[int] = None
    mid_milli_inr: Optional[int] = None
    bid_shares: Optional[int] = None
    ask_shares: Optional[int] = None
    imbalance_ppm: Optional[int] = None


def timing(row, current, previous, window):
    if current.source_us is None:
        row.flags.append(Flag.TIME)
    else:
        row.apparent_age_us = current.receive_us - current.source_us
        if row.apparent_age_us < 0:
            row.flags.append(Flag.CLOCK)
        if row.apparent_age_us > window.stale_us:
            row.flags.append(Flag.STALE)
    if previous is None:
        return
    row.arrival_gap_us = current.receive_us - previous.receive_us
    if row.arrival_gap_us < 0:
        row.flags.append(Flag.ARRIVAL)
    if row.arrival_gap_us > window.silence_us:
        row.flags.append(Flag.SILENCE)
    if current.source_us is not None and previous.source_us is not None:
        row.source_gap_us = current.source_us - previous.source_us
        if row.source_gap_us < 0:
            row.flags.append(Flag.EVENT)
    if current.sequence is not None and previous.sequence is not None:
        delta = current.sequence - previous.sequence
        if delta <= 0:
            row.flags.append(Flag.REGRESSION)
        elif delta > 1 and window.granularity == "event":
            row.flags.append(Flag.GAP)


def book_features(row, snapshot, window):
    bids, asks = snapshot.bids, snapshot.asks
    if bids and asks and bids[0].price_paise > asks[0].price_paise:
        row.flags.append(Flag.CROSSED)
    k = window.imbalance_levels
    if min(len(bids), len(asks)) < k:
        row.flags.append(Flag.DEPTH)
    if any(level.shares is None for level in bids[:k] + asks[:k]):
        row.flags.append(Flag.SIZE)
    if Flag.CROSSED in row.flags or Flag.STALE in row.flags:
        return
    if bids and asks:
        bid, ask = bids[0].price_paise, asks[0].price_paise
        row.spread_paise = ask - bid
        row.mid_milli_inr = (ask + bid) * 5
    for side, levels in (("bid_shares", bids), ("ask_shares", asks)):
        if len(levels) >= k and all(level.shares is not None for level in levels[:k]):
            setattr(row, side, sum(level.shares for level in levels[:k]))
    if row.bid_shares is None or row.ask_shares is None:
        return
    total = row.bid_shares + row.ask_shares
    if total:
        row.imbalance_ppm = round(Decimal((row.bid_shares - row.ask_shares) * 1_000_000) / total)
    else:
        row.flags.append(Flag.EMPTY)


def statistics(rows, name):
    values = [getattr(row, name) for row in rows if getattr(row, name) is not None]
    return {
        "count": len(values),
        "min": min(values, default=None),
        "max": max(values, default=None),
        "mean": ratio(sum(values), len(values)),
    }


def analyze(document, mode="fixture", required=None):
    fields(document, "schema_version window snapshots", "document")
    require(document["schema_version"] == VERSION, "schema_version", "UNSUPPORTED_SCHEMA")
    window = ObservationWindow.parse(document["window"], mode)
    capabilities = window.capabilities()
    if required is not None:
        require(isinstance(required, str), "required_feature")
        require(capabilities.get(required) is True, "required_feature", "MISSING_CAPABILITY")
    inputs = document["snapshots"]
    require(isinstance(inputs, list) and len(inputs) <= MAX_EVENTS, "snapshots")
    previous = None
    seen = set()
    rows = []
    accepted = []
    for raw in inputs:
        snapshot = DepthSnapshot.parse(raw, window)
        require(snapshot.id not in seen, "duplicate_snapshot_id")
        seen.add(snapshot.id)
        row = MicrostructureFeature(
            f"{window.id}/{snapshot.id}",
            snapshot.id,
            snapshot.receive_us,
            snapshot.source_us,
            snapshot.sequence,
            snapshot.session,
            [],
        )
        rows.append(row)
        if not window.start_us <= snapshot.receive_us < window.end_us:
            row.flags.append(Flag.OUTSIDE_WINDOW)
        if snapshot.session != "continuous":
            row.flags.append(Flag(snapshot.session.upper()))
        if row.flags:
            previous = None
            continue
        timing(row, snapshot, previous, window)
        book_features(row, snapshot, window)
        previous = snapshot
        accepted.append(row)

    rate = ratio(len(accepted) * 1_000_000, window.end_us - window.start_us)
    counts = Counter(flag.value for row in rows for flag in row.flags)
    return {
        "schema_version": VERSION,
        "window": asdict(window),
        "capabilities": capabilities,
        "features": [asdict(row) for row in rows],
        "summary": {
            "input_snapshots": len(rows),
            "continuous_arrivals": len(accepted),
            "excluded_snapshots": len(rows) - len(accepted),
            "received_snapshots_per_second": rate,
            "observed_updates_per_second": rate if capabilities["observed_update_rate"] else None,
            "quality_counts": dict(sorted(counts.items())),
            **{
                name: statistics(accepted, name)
                for name in (
                    "spread_paise",
                    "mid_milli_inr",
                    "imbalance_ppm",
                    "arrival_gap_us",
                    "apparent_age_us",
                )
            },
            "spread_coverage": ratio(
                sum(row.spread_paise is not None for row in accepted), len(accepted)
            ),
            "imbalance_coverage": ratio(
                sum(row.imbalance_ppm is not None for row in accepted), len(accepted)
            ),
        },
        "assumptions": ASSUMPTIONS.copy(),
        "broker_validation": "unverified",
    }
