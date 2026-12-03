from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.rag.chunking import Chunk, ChunkingParams, chunk_corpus
from app.rag.confidence import resolve_thresholds
from app.rag.corpus import PolicyDocument, load_corpus
from app.rag.embeddings import HashingEmbedder
from app.rag.retriever import HybridRetriever
from app.rag.settings import RagSettings
from app.rag.sparse import SparseEncoder
from app.rag.store import PolicyStore, open_store


@pytest.fixture(scope="session")
def settings() -> RagSettings:
    return RagSettings(embeddings_provider="hash")


@pytest.fixture(scope="session")
def documents(settings: RagSettings) -> list[PolicyDocument]:
    return load_corpus(settings.policies_dir)


@pytest.fixture(scope="session")
def params() -> ChunkingParams:
    return ChunkingParams()


@pytest.fixture(scope="session")
def chunks(documents: list[PolicyDocument], params: ChunkingParams) -> list[Chunk]:
    return chunk_corpus(documents, params)


@pytest.fixture
def store() -> Iterator[PolicyStore]:
    opened = open_store(collection="test_policies")
    yield opened
    opened.close()


@pytest.fixture
def retriever(store: PolicyStore, chunks: list[Chunk], params: ChunkingParams) -> HybridRetriever:
    embedder, encoder = HashingEmbedder(), SparseEncoder()
    store.ensure_index(chunks, embedder=embedder, sparse_encoder=encoder, params=params)
    return HybridRetriever(
        store=store,
        embedder=embedder,
        sparse_encoder=encoder,
        thresholds=resolve_thresholds("hash:hashing-v1"),
    )
