"""Deterministic ranking primitives: tokenisation, BM25 and reciprocal rank fusion."""

from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the to was were what which with".split()
)
RRF_K = 60


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]


def bm25(
    query: list[str], corpus: dict[str, list[str]], k1: float = 1.2, b: float = 0.75
) -> dict[str, float]:
    """Okapi BM25 over an in-memory candidate set. Only documents sharing a query term are scored."""
    if not corpus:
        return {}
    terms = set(query)
    counts = {key: Counter(tokens) for key, tokens in corpus.items()}
    average = sum(len(tokens) for tokens in corpus.values()) / len(corpus) or 1.0
    frequency = Counter(term for count in counts.values() for term in terms.intersection(count))
    total = len(corpus)
    scores: dict[str, float] = {}
    for key, count in counts.items():
        length = len(corpus[key])
        score = 0.0
        for term in sorted(terms.intersection(count)):
            idf = math.log1p((total - frequency[term] + 0.5) / (frequency[term] + 0.5))
            tf = count[term]
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average))
        if score > 0:
            scores[key] = score
    return scores


def ranked(scores: dict[str, float], limit: int) -> list[str]:
    """Best first; ties are broken by key so results never depend on insertion order."""
    return [key for key, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]]


def reciprocal_rank_fusion(rankings: list[list[str]], k: int = RRF_K) -> dict[str, float]:
    fused: dict[str, float] = {}
    for ranking in rankings:
        for position, key in enumerate(ranking, start=1):
            fused[key] = fused.get(key, 0.0) + 1.0 / (k + position)
    return fused
