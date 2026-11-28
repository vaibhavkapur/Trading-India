"""Offline, deterministic text embedding.

This is feature hashing over character trigrams, not a learned semantic model. It gives the
vector channel tolerance for inflections and spelling variants ("consolidation"/"consolidated")
that exact-term BM25 misses, with no model download and identical output on every machine.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

_TOKEN = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    name: str
    dimensions: int

    def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions
        self.name = f"hash-char3-{dimensions}"

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        normalized = " " + " ".join(_TOKEN.findall(text.lower())) + " "
        for i in range(len(normalized) - 2):
            digest = hashlib.blake2b(normalized[i : i + 3].encode("utf-8"), digest_size=8).digest()
            number = int.from_bytes(digest, "big")
            vector[number % self.dimensions] += 1.0 if (number >> 40) & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in vector))
        return [x / norm for x in vector] if norm else vector


def cosine(a: list[float], b: list[float]) -> float:
    """Dot product of two unit vectors."""
    return sum(x * y for x, y in zip(a, b))
