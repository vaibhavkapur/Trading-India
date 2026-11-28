"""Point-in-time hybrid search: BM25 and a vector channel fused by reciprocal rank.

Only the current revision of each document that was published by ``as_of`` is searchable, so a
historical query can never surface a later filing or a superseded passage.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from ..adapters.embedding import Embedder, cosine
from ..adapters.instrument_master import InstrumentResolver
from ..domain.ids import IST
from ..domain.models import SearchHit, SearchRequest, SearchResponse
from .evidence import passage_evidence
from .point_in_time import select_versions
from .ports import Store
from .ranking import bm25, ranked, reciprocal_rank_fusion, tokenize

CANDIDATE_LIMIT = 50


class SearchService:
    def __init__(self, store: Store, embedder: Embedder, instruments: InstrumentResolver) -> None:
        self.store = store
        self.embedder = embedder
        self.instruments = instruments

    def search(self, request: SearchRequest) -> SearchResponse:
        issuer_id = None
        if request.issuer:
            issuer_id = self.instruments.resolve(
                request.issuer, request.as_of.astimezone(IST).date()
            ).issuer_id
        hits = self.find(request.query, request.as_of, issuer_id, request.k, request.channel)
        self.store.increment("search_requests")
        if not hits:
            self.store.increment("search_empty")
        return SearchResponse(as_of=request.as_of, channel=request.channel, hits=hits)

    def find(
        self, query: str, as_of: datetime, issuer_id: Optional[str], k: int, channel: str = "hybrid"
    ) -> list[SearchHit]:
        selection = select_versions(self.store.list_documents(issuer_id, as_of), as_of)
        documents = {d.version_id: d for d in selection.current}
        chunks = {c.chunk_id: c for c in self.store.chunks_for_versions(selection.current_ids)}
        if not chunks:
            return []
        lexical_scores = bm25(
            tokenize(query), {key: tokenize(f"{c.context} {c.text}") for key, c in chunks.items()}
        )
        query_vector = self.embedder.embed(query)
        vector_scores = {key: cosine(query_vector, c.vector) for key, c in chunks.items()}
        vector_scores = {key: score for key, score in vector_scores.items() if score > 0}
        lexical = ranked(lexical_scores, CANDIDATE_LIMIT)
        vector = ranked(vector_scores, CANDIDATE_LIMIT)
        if channel == "lexical":
            scores = lexical_scores
        elif channel == "vector":
            scores = {key: vector_scores[key] for key in vector}
        else:
            scores = reciprocal_rank_fusion([lexical, vector])
        lexical_rank = {key: n for n, key in enumerate(lexical, start=1)}
        vector_rank = {key: n for n, key in enumerate(vector, start=1)}

        # The same sentence or table row often appears several times (standalone and consolidated
        # tables, the NSE and BSE copies of one filing, an unchanged note in a later filing). Each
        # distinct text is returned once, at the position of its best-ranked occurrence and quoting
        # its most recently published occurrence, so repeats cannot crowd out distinct passages.
        def text_of(key: str) -> str:
            return " ".join(chunks[key].text.split()).casefold()

        def recency(key: str) -> tuple[datetime, str, int]:
            chunk = chunks[key]
            return (documents[chunk.version_id].published_at, chunk.version_id, -chunk.start)

        newest: dict[str, str] = {}
        for key in scores:
            text = text_of(key)
            if text not in newest or recency(key) > recency(newest[text]):
                newest[text] = key
        hits: list[SearchHit] = []
        seen: set[str] = set()
        for key in ranked(scores, len(scores)):
            text = text_of(key)
            if text in seen:
                continue
            seen.add(text)
            chosen = chunks[newest[text]]
            hits.append(
                SearchHit(
                    score=round(scores[key], 6),
                    lexical_rank=lexical_rank.get(key),
                    vector_rank=vector_rank.get(key),
                    evidence=passage_evidence(documents[chosen.version_id], chosen),
                )
            )
            if len(hits) == k:
                break
        return hits
