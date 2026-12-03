from __future__ import annotations

import math

import pytest

from app.rag.embeddings import HashingEmbedder
from app.rag.sparse import SparseEncoder, stem, term_id, tokenize


def dot(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def test_tokenize_lowercases_stems_and_drops_stop_words() -> None:
    assert tokenize("The Refunds are being processed") == tokenize("refund processed")
    assert "the" not in tokenize("the invoice")


def test_stem_folds_plurals_and_leaves_short_tokens_and_digits() -> None:
    assert stem("refunds") == stem("refund")
    assert stem("ch_80011") == "ch_80011"
    assert stem("api") == "api"


def test_term_ids_are_stable_integers() -> None:
    assert term_id("refund") == term_id("refund")
    assert term_id("refund") != term_id("invoice")


def test_sparse_encoding_is_deterministic_and_saturates_term_frequency() -> None:
    encoder = SparseEncoder()
    once, many = encoder.encode_passages(["refund policy details", "refund " * 40 + "policy"])
    assert once.indices == encoder.encode_passages(["refund policy details"])[0].indices
    weight = {i: v for i, v in zip(many.indices, many.values, strict=True)}[term_id("refund")]
    assert weight < 40 * 1.0
    assert weight < 2.2 + 1e-9  # BM25 saturation bound: k1 + 1


def test_query_encoding_is_binary_and_empty_for_stop_words_only() -> None:
    encoder = SparseEncoder()
    assert encoder.encode_query("what is the").is_empty()
    query = encoder.encode_query("refund refund window")
    assert len(query.indices) == len(set(query.indices)) == 2
    assert set(query.values) == {1.0}


def test_hashing_embedder_is_normalised_deterministic_and_sized() -> None:
    embedder = HashingEmbedder(dimension=256)
    vector = embedder.embed_query("How do I rotate an API key?")
    assert len(vector) == embedder.dimension == 256
    assert math.isclose(dot(vector, vector), 1.0, rel_tol=1e-9)
    assert vector == HashingEmbedder(dimension=256).embed_query("How do I rotate an API key?")


def test_hashing_embedder_ranks_related_text_above_unrelated() -> None:
    embedder = HashingEmbedder()
    query = embedder.embed_query("refund window for a Pro subscription")
    related, unrelated = embedder.embed_passages(
        ["Pro charges are refunded in full within 30 days.", "Weather is sunny in Phoenix today."]
    )
    assert dot(query, related) > dot(query, unrelated)


def test_hashing_embedder_returns_zero_vector_for_empty_text() -> None:
    assert not any(HashingEmbedder().embed_query("   "))


def test_hashing_embedder_rejects_tiny_dimension() -> None:
    with pytest.raises(ValueError):
        HashingEmbedder(dimension=4)
