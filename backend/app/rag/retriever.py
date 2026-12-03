"""Hybrid retriever: dense and lexical search over the policy collection, fused with RRF.

One search does this:

1. Put the customer's plan into the query when a tier is given. "Can I get a refund?" from
   an Enterprise customer means "can an Enterprise customer get a refund?". The tier filter
   alone only removes other plans' documents, while the shared documents still hold one
   section per plan, so the plan name is appended to the text that is embedded.
2. Embed the query twice: a dense vector (meaning) and a sparse term vector (exact words).
3. Ask the store for the top `candidates` of each ranking in one batch request, both with
   the same tier filter. `tier=None` searches everything. A tier restricts the search to
   documents tagged `all` or that tier, so a Pro customer is never shown Enterprise terms.
4. Fuse the two ranked lists with weighted reciprocal rank fusion (see fusion.py) and keep
   `top_k`.
5. Attach to every hit its fused score, its dense cosine, and its lexical score. The dense
   cosine is filled in even for a passage that only the lexical ranking found, from the
   stored vector, because the confidence band is defined on cosine similarity.
6. Band the evidence (see confidence.py).

Why hybrid, and why these fusion settings. evals/report.md compares the strategies on the
golden set. Dense search carries paraphrases but misses queries that hinge on an exact
token: it does not find the passage for a ticket id or a charge id. The lexical ranking
finds those and is close to noise for conversational paraphrases, where the overlapping
words are incidental. Fusing the two with the textbook settings (equal weights, k=60)
lets that noise outvote the semantic top hit, because with only a few dozen candidates
k=60 flattens the ranks until mere presence in both lists decides. The defaults here are
therefore top-heavy (a small k) with the lexical list as the junior partner
(`sparse_weight` below 1): the first places of either list matter, a passage that leads the
lexical ranking still reaches the top, and a weak lexical match cannot displace a strong
semantic one.

The embedding model and the embedded Qdrant engine are synchronous, so the whole search
runs in a worker thread and the event loop stays free for streaming.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Collection, Sequence
from typing import Any

from app.contracts.domain import ChaosFlags, RetrievalResult, RetrievedChunk, Tier
from app.contracts.interfaces import RetrievalError
from app.core.clock import monotonic_ms

from .confidence import Thresholds, assess, novel_terms
from .embeddings import Embedder, EmbeddingError, embedder_key
from .fusion import reciprocal_rank_fusion
from .settings import RetrievalStrategy
from .sparse import SparseEncoder
from .store import Candidates, PolicyStore, StoredHit, StoreError

STRATEGY_LABELS: dict[str, str] = {"hybrid": "hybrid-rrf", "dense": "dense"}


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


def with_tier_context(query: str, tier: Tier) -> str:
    """The text that is embedded for a customer on a known plan."""
    return f"{query} ({tier.value.capitalize()} plan)"


class HybridRetriever:
    def __init__(
        self,
        *,
        store: PolicyStore,
        embedder: Embedder,
        sparse_encoder: SparseEncoder,
        thresholds: Thresholds,
        vocabulary: Collection[str] | None = None,
        top_k: int = 5,
        candidates: int = 20,
        rrf_k: int = 5,
        sparse_weight: float = 0.5,
        strategy: RetrievalStrategy = "hybrid",
        tier_context: bool = True,
    ) -> None:
        """`vocabulary` is the set of stems the corpus uses. None disables the novelty cap."""
        if top_k < 1 or candidates < 1:
            raise ValueError("top_k and candidates must be at least 1")
        if sparse_weight < 0:
            raise ValueError("sparse_weight must not be negative")
        self._store = store
        self._embedder = embedder
        self._sparse_encoder = sparse_encoder
        self._thresholds = thresholds
        self._vocabulary = vocabulary
        self._top_k = top_k
        self._candidates = candidates
        self._rrf_k = rrf_k
        self._sparse_weight = sparse_weight
        self._strategy: RetrievalStrategy = strategy
        self._tier_context = tier_context

    @property
    def strategy(self) -> str:
        return STRATEGY_LABELS[self._strategy]

    async def search(
        self,
        query: str,
        *,
        tier: Tier | None = None,
        top_k: int | None = None,
        chaos: ChaosFlags | None = None,
    ) -> RetrievalResult:
        if chaos is not None and chaos.retrieval_down:
            raise RetrievalError("retrieval is unavailable (simulated outage)")
        if top_k is not None and top_k < 1:
            raise ValueError("top_k must be at least 1")
        try:
            return await asyncio.to_thread(self._search_sync, query, tier, top_k or self._top_k)
        except (StoreError, EmbeddingError) as exc:
            raise RetrievalError(str(exc)) from exc

    async def health(self) -> dict[str, Any]:
        """Collection status and counts. Never raises: a broken store reports `down`."""
        report: dict[str, Any] = {
            "mode": self._store.mode,
            "collection": self._store.collection,
            "embedder": embedder_key(self._embedder),
            "strategy": self.strategy,
        }
        try:
            stats = await asyncio.to_thread(self._store.stats)
        except StoreError as exc:
            return {**report, "status": "down", "detail": str(exc)}
        manifest = stats.manifest
        ready = stats.exists and manifest is not None and stats.points == manifest.chunks
        return {
            **report,
            "status": "ok" if ready and stats.status == "green" else "degraded",
            "collection_status": stats.status,
            "chunks": stats.points,
            "documents": manifest.documents if manifest else None,
            "fingerprint": manifest.fingerprint if manifest else None,
        }

    def close(self) -> None:
        """Release the store. The embedded on-disk mode holds a directory lock until then."""
        self._store.close()

    # ------------------------------------------------------------------ internals

    def _search_sync(self, query: str, tier: Tier | None, top_k: int) -> RetrievalResult:
        started = monotonic_ms()
        tier_value = tier.value if tier is not None else None
        hits: list[RetrievedChunk] = []
        text = query.strip()
        search_text = text
        if text and tier is not None and self._tier_context:
            search_text = with_tier_context(text, tier)
        dense_query = self._embedder.embed_query(search_text) if text else []
        # A query with nothing to embed (blank, or only punctuation for the hashing
        # embedder) has no evidence: skip the store and let the band come out low.
        if any(dense_query):
            sparse_query = (
                self._sparse_encoder.encode_query(search_text)
                if self._strategy == "hybrid"
                else None
            )
            candidates = self._store.search(
                dense=dense_query,
                sparse=sparse_query,
                limit=max(self._candidates, top_k),
                tier=tier_value,
            )
            hits = self._rank(dense_query, candidates, top_k)
        novel = novel_terms(text, self._vocabulary) if self._vocabulary is not None else []
        return RetrievalResult(
            query=query,
            tier_filter=tier_value,
            strategy=self.strategy,
            hits=hits,
            confidence=assess(hits, self._thresholds, novel=novel),
            latency_ms=round(monotonic_ms() - started, 2),
        )

    def _rank(
        self, dense_query: Sequence[float], candidates: Candidates, top_k: int
    ) -> list[RetrievedChunk]:
        dense = {hit.chunk_id: hit for hit in candidates.dense}
        sparse = {hit.chunk_id: hit for hit in candidates.sparse}
        if self._strategy == "dense":
            return [
                _to_chunk(hit, rank=rank, score=hit.score, dense_score=hit.score, sparse_score=None)
                for rank, hit in enumerate(candidates.dense[:top_k], start=1)
            ]

        fused = reciprocal_rank_fusion(
            [list(dense), list(sparse)], k=self._rrf_k, weights=[1.0, self._sparse_weight]
        )
        ranked: list[RetrievedChunk] = []
        for rank, item in enumerate(fused[:top_k], start=1):
            dense_hit, sparse_hit = dense.get(item.key), sparse.get(item.key)
            if dense_hit is not None:
                dense_score: float | None = dense_hit.score
            elif sparse_hit is not None and sparse_hit.dense_vector is not None:
                dense_score = cosine(dense_query, sparse_hit.dense_vector)
            else:
                dense_score = None
            source = dense_hit or sparse_hit
            assert source is not None  # every fused key came from one of the two lists
            ranked.append(
                _to_chunk(
                    source,
                    rank=rank,
                    score=item.score,
                    dense_score=dense_score,
                    sparse_score=sparse_hit.score if sparse_hit is not None else None,
                )
            )
        return ranked


def _to_chunk(
    hit: StoredHit,
    *,
    rank: int,
    score: float,
    dense_score: float | None,
    sparse_score: float | None,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=hit.chunk_id,
        doc_id=hit.doc_id,
        title=hit.title,
        section=hit.section,
        tier=hit.tier,
        text=hit.text,
        rank=rank,
        score=round(score, 6),
        dense_score=round(dense_score, 4) if dense_score is not None else None,
        sparse_score=round(sparse_score, 4) if sparse_score is not None else None,
    )
