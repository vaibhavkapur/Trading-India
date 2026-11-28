"""Seeded random streams."""

from __future__ import annotations

import hashlib
import random


def derive_rng(seed: int, stream: str) -> random.Random:
    """An independent, reproducible random stream for one purpose.

    Separate streams mean that turning one stochastic feature on does not shift the
    draws seen by another. Only integer draws (``randrange``) are taken from these
    streams, which are stable across Python versions and platforms.
    """
    digest = hashlib.sha256(f"{seed}:{stream}".encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))
