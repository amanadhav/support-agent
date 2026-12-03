"""Wires the retrieval engine from settings. The composition root calls only this module.

    retriever = build_retriever()     # loads the corpus, makes sure the index matches it
    info = rag_info()                 # what /api/config reports about retrieval

`build_retriever` raises RetrievalError when the embedding model or the vector store is
unavailable, so the caller can start in degraded mode. Configuration mistakes (a broken
policy file, thresholds missing for an uncalibrated embedder) raise ValueError subclasses
and should stop the process: they will not fix themselves on a retry.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from app.contracts.api import RagInfo
from app.contracts.interfaces import RetrievalError

from .chunking import Chunk, ChunkingParams, chunk_corpus
from .confidence import Thresholds, resolve_thresholds
from .corpus import load_corpus
from .embeddings import (
    Embedder,
    EmbeddingError,
    FastEmbedEmbedder,
    HashingEmbedder,
    OpenAIEmbedder,
)
from .retriever import STRATEGY_LABELS, HybridRetriever
from .settings import RagSettings
from .sparse import SparseEncoder, tokenize
from .store import PolicyStore, StoreError, open_store

log = logging.getLogger(__name__)


def chunking_params(settings: RagSettings) -> ChunkingParams:
    return ChunkingParams(max_words=settings.chunk_size, overlap_words=settings.chunk_overlap)


def load_chunks(settings: RagSettings) -> list[Chunk]:
    return chunk_corpus(load_corpus(settings.policies_dir), chunking_params(settings))


def corpus_vocabulary(chunks: Iterable[Chunk]) -> frozenset[str]:
    """Every stem the indexed text uses. The confidence band checks query terms against it."""
    return frozenset(term for chunk in chunks for term in tokenize(chunk.embed_text))


def configured_thresholds(settings: RagSettings) -> Thresholds:
    key = f"{settings.embeddings_provider}:{settings.resolved_embedding_model}"
    return resolve_thresholds(key, high=settings.high_threshold, low=settings.low_threshold)


def build_embedder(settings: RagSettings) -> Embedder:
    model = settings.resolved_embedding_model
    if settings.embeddings_provider == "hash":
        return HashingEmbedder()
    if settings.embeddings_provider == "openai":
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        return OpenAIEmbedder(model, api_key=api_key, base_url=settings.openai_base_url)
    return FastEmbedEmbedder(model, cache_dir=settings.embedding_cache_dir)


def open_configured_store(settings: RagSettings) -> PolicyStore:
    """Remote when QDRANT_URL is set, otherwise the embedded store under RAG_QDRANT_PATH."""
    api_key = settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None
    return open_store(
        collection=settings.qdrant_collection,
        url=settings.qdrant_url,
        api_key=api_key,
        path=settings.qdrant_path,
        timeout_s=settings.qdrant_timeout_s,
    )


def build_retriever(
    settings: RagSettings | None = None,
    *,
    embedder: Embedder | None = None,
    store: PolicyStore | None = None,
    force_reindex: bool = False,
) -> HybridRetriever:
    """Build a ready retriever: corpus loaded, index verified or rebuilt.

    `embedder` and `store` are injection points for tests and the eval harness. By default
    both come from the settings.
    """
    settings = settings or RagSettings()
    thresholds = configured_thresholds(settings)
    params = chunking_params(settings)
    chunks = chunk_corpus(load_corpus(settings.policies_dir), params)
    sparse_encoder = SparseEncoder()

    owns_store = store is None
    try:
        embedder = embedder or build_embedder(settings)
        store = store or open_configured_store(settings)
    except (StoreError, EmbeddingError) as exc:
        raise RetrievalError(f"retrieval engine is unavailable: {exc}") from exc
    try:
        report = store.ensure_index(
            chunks,
            embedder=embedder,
            sparse_encoder=sparse_encoder,
            params=params,
            force=force_reindex,
        )
    except (StoreError, EmbeddingError) as exc:
        if owns_store:
            store.close()  # release the directory lock of the embedded store
        raise RetrievalError(f"retrieval engine is unavailable: {exc}") from exc

    log.info(
        "policy index %s (%s): %d chunks from %d documents, mode=%s, embedder=%s, %.0f ms",
        "rebuilt" if report.rebuilt else "reused",
        report.reason,
        report.manifest.chunks,
        report.manifest.documents,
        store.mode,
        report.manifest.embedder,
        report.elapsed_ms,
    )
    return HybridRetriever(
        store=store,
        embedder=embedder,
        sparse_encoder=sparse_encoder,
        thresholds=thresholds,
        vocabulary=corpus_vocabulary(chunks),
        top_k=settings.top_k,
        candidates=settings.candidates,
        rrf_k=settings.rrf_k,
        sparse_weight=settings.sparse_weight,
        strategy=settings.strategy,
    )


def rag_info(settings: RagSettings | None = None) -> RagInfo:
    """Retrieval facts for /api/config.

    Counts come from the corpus on disk, not from the store, so this works without opening
    the vector store (the embedded mode allows only one open handle). `build_retriever`
    guarantees the index matches the same corpus.
    """
    settings = settings or RagSettings()
    thresholds = configured_thresholds(settings)
    chunks = load_chunks(settings)
    return RagInfo(
        strategy=STRATEGY_LABELS[settings.strategy],
        embedding_model=settings.resolved_embedding_model,
        top_k=settings.top_k,
        high_threshold=thresholds.high,
        low_threshold=thresholds.low,
        documents=len({chunk.doc_id for chunk in chunks}),
        chunks=len(chunks),
    )
