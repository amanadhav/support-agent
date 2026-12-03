from __future__ import annotations

import dataclasses

import pytest

from app.contracts.domain import ChaosFlags, ConfidenceBand, Tier
from app.contracts.interfaces import RetrievalError
from app.rag.chunking import Chunk, ChunkingParams
from app.rag.embeddings import HashingEmbedder
from app.rag.factory import build_retriever, rag_info
from app.rag.retriever import HybridRetriever
from app.rag.settings import RagSettings
from app.rag.sparse import SparseEncoder
from app.rag.store import PolicyStore, StoreError, point_id


def ensure(store: PolicyStore, chunks: list[Chunk], params: ChunkingParams, **kwargs):
    return store.ensure_index(
        chunks,
        embedder=kwargs.pop("embedder", HashingEmbedder()),
        sparse_encoder=SparseEncoder(),
        params=params,
        **kwargs,
    )


def test_first_index_builds_then_reingest_is_a_no_op(store, chunks, params) -> None:
    first = ensure(store, chunks, params)
    assert first.rebuilt and first.manifest.chunks == len(chunks)
    second = ensure(store, chunks, params)
    assert not second.rebuilt
    assert second.manifest.fingerprint == first.manifest.fingerprint
    assert store.stats().points == len(chunks)


def test_changed_content_triggers_a_rebuild(store, chunks, params) -> None:
    ensure(store, chunks, params)
    edited = [dataclasses.replace(chunks[0], text=chunks[0].text + " Extra sentence.")]
    edited += chunks[1:]
    report = ensure(store, edited, params)
    assert report.rebuilt


def test_changed_chunking_params_or_embedder_trigger_a_rebuild(store, chunks, params) -> None:
    ensure(store, chunks, params)
    assert ensure(store, chunks, ChunkingParams(max_words=120, overlap_words=20)).rebuilt
    assert ensure(store, chunks, ChunkingParams(max_words=120, overlap_words=20)).rebuilt is False
    assert ensure(
        store,
        chunks,
        ChunkingParams(max_words=120, overlap_words=20),
        embedder=HashingEmbedder(512),
    ).rebuilt


def test_force_rebuilds_and_empty_corpus_is_refused(store, chunks, params) -> None:
    ensure(store, chunks, params)
    assert ensure(store, chunks, params, force=True).reason == "forced"
    with pytest.raises(StoreError, match="empty corpus"):
        ensure(store, [], params)


def test_point_ids_are_deterministic_uuids(chunks) -> None:
    assert point_id(chunks[0].chunk_id) == point_id(chunks[0].chunk_id)
    assert point_id(chunks[0].chunk_id) != point_id(chunks[1].chunk_id)
    assert len(point_id("x")) == 36


async def test_health_reports_ok_after_indexing_and_degraded_before(store, chunks, params):
    embedder, encoder = HashingEmbedder(), SparseEncoder()
    from app.rag.confidence import resolve_thresholds

    retriever = HybridRetriever(
        store=store,
        embedder=embedder,
        sparse_encoder=encoder,
        thresholds=resolve_thresholds("hash:hashing-v1"),
    )
    assert (await retriever.health())["status"] == "degraded"
    ensure(store, chunks, params)
    health = await retriever.health()
    assert health["status"] == "ok"
    assert health["chunks"] == len(chunks)
    assert health["mode"] == "memory"


async def test_search_returns_ranked_hits_with_scores(retriever) -> None:
    result = await retriever.search("How long is the password reset link valid?")
    assert result.strategy == "hybrid-rrf"
    assert result.tier_filter is None
    assert [hit.rank for hit in result.hits] == list(range(1, len(result.hits) + 1))
    assert result.hits[0].doc_id in {"account-security", "identity-verification"}
    assert all(hit.dense_score is not None for hit in result.hits)
    scores = [hit.score for hit in result.hits]
    assert scores == sorted(scores, reverse=True)
    assert result.confidence.band in {ConfidenceBand.HIGH, ConfidenceBand.MEDIUM}


async def test_top_k_limits_hits_and_rejects_nonsense(retriever) -> None:
    assert len((await retriever.search("refund window", top_k=2)).hits) == 2
    with pytest.raises(ValueError):
        await retriever.search("refund window", top_k=0)


@pytest.mark.parametrize("tier", [Tier.FREE, Tier.PRO, Tier.ENTERPRISE])
async def test_tier_filter_only_returns_all_or_matching_documents(retriever, tier) -> None:
    result = await retriever.search(
        "What support do I get and how fast is the response?", tier=tier
    )
    assert result.tier_filter == tier.value
    assert result.hits
    assert {hit.tier for hit in result.hits} <= {"all", tier.value}


async def test_no_tier_searches_every_document(retriever) -> None:
    result = await retriever.search("SSO SAML SCIM audit logs", top_k=10)
    assert "enterprise" in {hit.tier for hit in result.hits}


async def test_blank_query_has_no_hits_and_low_confidence(retriever) -> None:
    result = await retriever.search("   ")
    assert result.hits == []
    assert result.confidence.band is ConfidenceBand.LOW


async def test_unrelated_query_is_not_high_confidence(retriever) -> None:
    result = await retriever.search("What will the weather be in Paris tomorrow?")
    assert result.confidence.band is not ConfidenceBand.HIGH


async def test_retrieval_down_chaos_raises_retrieval_error(retriever) -> None:
    with pytest.raises(RetrievalError):
        await retriever.search("refund window", chaos=ChaosFlags(retrieval_down=True))
    assert (await retriever.search("refund window", chaos=ChaosFlags())).hits


async def test_store_failure_surfaces_as_retrieval_error(retriever, store) -> None:
    store.close()
    with pytest.raises(RetrievalError):
        await retriever.search("refund window")
    assert (await retriever.health())["status"] == "down"


async def test_build_retriever_from_settings_end_to_end(tmp_path) -> None:
    settings = RagSettings(embeddings_provider="hash", qdrant_path=tmp_path / "q")
    first = build_retriever(settings)
    try:
        result = await first.search("refund window for Pro", tier=Tier.PRO)
        assert result.hits[0].doc_id in {"refunds-and-cancellations", "pro-tier-guide"}
    finally:
        first.close()
    second = build_retriever(settings)  # reopens the persisted index without rebuilding
    try:
        assert (await second.health())["status"] == "ok"
    finally:
        second.close()


def test_rag_info_reports_counts_and_thresholds(chunks) -> None:
    info = rag_info(RagSettings(embeddings_provider="hash", high_threshold=0.5, low_threshold=0.1))
    assert info.documents == len({chunk.doc_id for chunk in chunks})
    assert info.chunks == len(chunks)
    assert (info.high_threshold, info.low_threshold) == (0.5, 0.1)
    assert info.embedding_model == "hashing-v1"


def test_settings_reject_inconsistent_values() -> None:
    with pytest.raises(ValueError, match="OVERLAP"):
        RagSettings(chunk_size=100, chunk_overlap=60)
    with pytest.raises(ValueError, match="LOW_THRESHOLD"):
        RagSettings(high_threshold=0.3, low_threshold=0.4)


def test_environment_overrides_thresholds(monkeypatch) -> None:
    monkeypatch.setenv("RAG_HIGH_THRESHOLD", "0.9")
    monkeypatch.setenv("RAG_LOW_THRESHOLD", "0.2")
    monkeypatch.setenv("RAG_EMBEDDINGS_PROVIDER", "hash")
    info = rag_info()
    assert (info.high_threshold, info.low_threshold) == (0.9, 0.2)
