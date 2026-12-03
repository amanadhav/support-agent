"""Embedded on-disk store: a rebuild must replace the index, never merge into the old one.

qdrant-client's local `delete_collection` removes the collection directory with errors
ignored. On Windows the open storage file cannot be removed, so the old points used to
reappear in the recreated collection. These tests run the store against a real directory.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.rag.chunking import Chunk, ChunkingParams
from app.rag.embeddings import HashingEmbedder
from app.rag.sparse import SparseEncoder
from app.rag.store import PolicyStore, StoreError, open_store, point_id


@pytest.fixture
def disk_store(tmp_path: Path) -> Iterator[PolicyStore]:
    opened = open_store(collection="disk_policies", path=tmp_path / "qdrant")
    yield opened
    opened.close()


def ensure(store: PolicyStore, chunks: list[Chunk], params: ChunkingParams, **kwargs):
    return store.ensure_index(
        chunks,
        embedder=kwargs.pop("embedder", HashingEmbedder()),
        sparse_encoder=SparseEncoder(),
        params=params,
        **kwargs,
    )


def edit_first_chunk(chunks: list[Chunk]) -> list[Chunk]:
    """What a one-sentence policy edit does: the content hash in the chunk id changes."""
    first = chunks[0]
    edited = dataclasses.replace(
        first,
        chunk_id=f"{first.chunk_id}-edited",
        text=f"{first.text} One more sentence.",
        embed_text=f"{first.embed_text} One more sentence.",
    )
    return [edited, *chunks[1:]]


def stored_ids(store: PolicyStore) -> set[str]:
    return {str(pid) for pid in store.point_ids()}


def test_rebuild_after_edit_leaves_exactly_the_new_chunks(disk_store, chunks, params) -> None:
    ensure(disk_store, chunks, params)
    edited = edit_first_chunk(chunks)
    report = ensure(disk_store, edited, params)

    assert report.rebuilt and report.reason == "fingerprint changed"
    assert disk_store.stats().points == len(edited)
    assert stored_ids(disk_store) == {point_id(chunk.chunk_id) for chunk in edited}


def test_index_settles_after_a_rebuild(disk_store, chunks, params) -> None:
    ensure(disk_store, chunks, params)
    edited = edit_first_chunk(chunks)
    ensure(disk_store, edited, params)

    assert ensure(disk_store, edited, params).rebuilt is False
    assert ensure(disk_store, edited, params).rebuilt is False


def test_rebuild_after_embedder_dimension_change(disk_store, chunks, params) -> None:
    ensure(disk_store, chunks, params)
    report = ensure(disk_store, chunks, params, embedder=HashingEmbedder(512))

    assert report.rebuilt
    assert disk_store.stats().points == len(chunks)
    assert ensure(disk_store, chunks, params, embedder=HashingEmbedder(512)).rebuilt is False


def test_removed_chunks_do_not_survive_a_rebuild(disk_store, chunks, params) -> None:
    ensure(disk_store, chunks, params)
    shrunk = chunks[:-3]
    ensure(disk_store, shrunk, params)

    assert stored_ids(disk_store) == {point_id(chunk.chunk_id) for chunk in shrunk}


def test_index_survives_reopening_the_directory(tmp_path, chunks, params) -> None:
    path = tmp_path / "qdrant"
    first = open_store(collection="disk_policies", path=path)
    ensure(first, chunks, params)
    first.close()

    second = open_store(collection="disk_policies", path=path)
    try:
        assert ensure(second, chunks, params).rebuilt is False
    finally:
        second.close()


def test_second_process_gets_an_actionable_error(tmp_path) -> None:
    path = tmp_path / "qdrant"
    first = open_store(collection="disk_policies", path=path)
    try:
        with pytest.raises(StoreError, match="one process per directory"):
            open_store(collection="disk_policies", path=path)
    finally:
        first.close()
