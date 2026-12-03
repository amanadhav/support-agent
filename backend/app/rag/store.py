"""Qdrant vector store for policy chunks.

One collection holds every chunk with two named vectors: `dense` (cosine) and `sparse`
(BM25-style term weights with Qdrant's IDF modifier). Keeping both on the same point means
one upsert indexes a chunk for both rankings and one batch request searches both.

Three deployment modes share this code path:

* memory: an ephemeral embedded collection, used by the tests and the eval harness.
* local: the embedded engine persisted under a directory (default backend/data/qdrant).
  Zero infrastructure for development and small deployments.
* remote: a Qdrant server or Qdrant Cloud, selected by QDRANT_URL (and QDRANT_API_KEY).

What the embedded engine does and does not do (checked against qdrant-client 1.20):
named dense and sparse vectors, the IDF modifier, payload filters, batch queries, and
collection metadata all behave like the server. Search is exact brute force, which is the
right tool for a few hundred chunks. Payload indexes are ignored (the client only warns),
so the index on `tier` is created in remote mode only. A storage directory can be opened by
one process at a time: the API server and the ingest CLI cannot hold it together, which the
error message from `open_store` spells out. The embedded engine is also not safe for
concurrent calls, so embedded modes serialise access with a lock. Remote mode does not.

Idempotent ingestion. Point ids are UUIDv5 values derived from chunk ids, so indexing the
same chunk twice overwrites one point. The collection stores a manifest in its metadata
(needs Qdrant 1.16 or newer on a server): a fingerprint of everything that determines the
vectors and payloads, plus the expected counts. `ensure_index` compares the manifest and
the live point count with what the current corpus would produce, and rebuilds only when
they differ. The manifest is written after the last upsert, so an ingest that died halfway
is detected as incomplete and redone instead of being served.

A rebuild drops and recreates the collection. That is the simplest correct behaviour when
the embedder or its dimension changes, and it takes seconds for this corpus. The trade-off
is a short window with a partial index on a shared remote server. A larger corpus would
build into a new collection and switch an alias.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from qdrant_client import QdrantClient, models

from app.core.clock import monotonic_ms

from .chunking import Chunk, ChunkingParams
from .embeddings import Embedder, embedder_key
from .sparse import SparseEncoder, SparseVector

DENSE_VECTOR = "dense"
SPARSE_VECTOR = "sparse"
TIER_FIELD = "tier"
TIER_ALL = "all"
# Bump when the payload layout or the way text is encoded changes without the corpus,
# the embedder name, or the chunking parameters changing.
SCHEMA_VERSION = 1

_POINT_NAMESPACE = uuid.UUID("6f1c7a52-3d0b-4c1e-9a43-5b1f0e2d7c88")
_UPSERT_BATCH = 64

StoreMode = Literal["memory", "local", "remote"]


class StoreError(RuntimeError):
    """The vector store is unreachable, locked, or returned something unusable."""


@dataclass(frozen=True, slots=True)
class IndexManifest:
    """What the collection was built from. Stored as collection metadata."""

    fingerprint: str
    documents: int
    chunks: int
    embedder: str

    @classmethod
    def from_metadata(cls, metadata: dict[str, Any] | None) -> IndexManifest | None:
        if not metadata:
            return None
        try:
            return cls(
                fingerprint=str(metadata["fingerprint"]),
                documents=int(metadata["documents"]),
                chunks=int(metadata["chunks"]),
                embedder=str(metadata["embedder"]),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True, slots=True)
class IndexReport:
    rebuilt: bool
    reason: str
    manifest: IndexManifest
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class StoreStats:
    mode: StoreMode
    collection: str
    exists: bool
    status: str | None  # Qdrant collection status: green, yellow, grey, or red
    points: int
    manifest: IndexManifest | None


@dataclass(frozen=True, slots=True)
class StoredHit:
    chunk_id: str
    doc_id: str
    title: str
    section: str
    tier: str
    text: str
    score: float
    dense_vector: list[float] | None = None  # returned with sparse hits, see search()


@dataclass(frozen=True, slots=True)
class Candidates:
    dense: list[StoredHit]
    sparse: list[StoredHit]


def point_id(chunk_id: str) -> str:
    """Deterministic Qdrant point id for a chunk (Qdrant ids must be integers or UUIDs)."""
    return str(uuid.uuid5(_POINT_NAMESPACE, chunk_id))


def corpus_fingerprint(
    chunks: Sequence[Chunk],
    *,
    embedder: Embedder,
    sparse_signature: str,
    params: ChunkingParams,
) -> str:
    """Hash of everything that determines the stored vectors and payloads."""
    digest = hashlib.sha256()
    header = {
        "schema": SCHEMA_VERSION,
        "embedder": embedder_key(embedder),
        "dimension": embedder.dimension,
        "sparse": sparse_signature,
        "chunking": asdict(params),
    }
    digest.update(json.dumps(header, sort_keys=True).encode("utf-8"))
    for chunk in chunks:
        record = [
            chunk.chunk_id,
            chunk.title,
            chunk.section,
            chunk.tier,
            list(chunk.tags),
            chunk.text,
            chunk.embed_text,
        ]
        digest.update(json.dumps(record).encode("utf-8"))
    return digest.hexdigest()[:16]


def _payload(chunk: Chunk) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "doc_id": chunk.doc_id,
        "title": chunk.title,
        "section": chunk.section,
        TIER_FIELD: chunk.tier,
        "tags": list(chunk.tags),
        "position": chunk.position,
        "text": chunk.text,
    }


def _tier_filter(tier: str | None) -> models.Filter | None:
    """None searches everything. A tier matches documents tagged `all` or that tier."""
    if tier is None:
        return None
    return models.Filter(
        must=[
            models.FieldCondition(key=TIER_FIELD, match=models.MatchAny(any=[TIER_ALL, tier])),
        ]
    )


def _to_hit(point: models.ScoredPoint) -> StoredHit:
    payload = point.payload or {}
    vector = point.vector.get(DENSE_VECTOR) if isinstance(point.vector, dict) else None
    return StoredHit(
        chunk_id=str(payload["chunk_id"]),
        doc_id=str(payload["doc_id"]),
        title=str(payload["title"]),
        section=str(payload["section"]),
        tier=str(payload[TIER_FIELD]),
        text=str(payload["text"]),
        score=float(point.score),
        dense_vector=[float(value) for value in vector] if isinstance(vector, list) else None,
    )


class PolicyStore:
    def __init__(self, client: QdrantClient, *, collection: str, mode: StoreMode) -> None:
        self._client = client
        self.collection = collection
        self.mode: StoreMode = mode
        self._lock: AbstractContextManager[Any] = (
            nullcontext() if mode == "remote" else threading.RLock()
        )

    # ------------------------------------------------------------------ indexing

    def ensure_index(
        self,
        chunks: Sequence[Chunk],
        *,
        embedder: Embedder,
        sparse_encoder: SparseEncoder,
        params: ChunkingParams,
        force: bool = False,
    ) -> IndexReport:
        """Make the collection match `chunks`. Rebuilds only when something changed."""
        if not chunks:
            raise StoreError("refusing to index an empty corpus")
        started = monotonic_ms()
        expected = IndexManifest(
            fingerprint=corpus_fingerprint(
                chunks,
                embedder=embedder,
                sparse_signature=sparse_encoder.signature,
                params=params,
            ),
            documents=len({chunk.doc_id for chunk in chunks}),
            chunks=len(chunks),
            embedder=embedder_key(embedder),
        )
        with self._lock:
            reason = "forced" if force else self._rebuild_reason(expected)
            if reason is None:
                return IndexReport(False, "up to date", expected, monotonic_ms() - started)

            # Embed before touching the collection, so a failing embedder leaves the old
            # index in place instead of an empty one.
            texts = [chunk.embed_text for chunk in chunks]
            dense = embedder.embed_passages(texts)
            sparse = sparse_encoder.encode_passages(texts)
            try:
                self._recreate(embedder.dimension)
                self._upsert(chunks, dense, sparse)
                self._verify_point_count(len(chunks))
                self._client.update_collection(self.collection, metadata=asdict(expected))
            except Exception as exc:
                raise StoreError(f"indexing into {self.collection!r} failed: {exc}") from exc
        return IndexReport(True, reason, expected, monotonic_ms() - started)

    def _rebuild_reason(self, expected: IndexManifest) -> str | None:
        stats = self.stats()
        if not stats.exists:
            return "collection missing"
        if stats.manifest is None:
            return "no manifest (interrupted or foreign index)"
        if stats.manifest.fingerprint != expected.fingerprint:
            return "fingerprint changed"
        if stats.points != expected.chunks:
            return f"incomplete index ({stats.points} of {expected.chunks} points)"
        return None

    def _recreate(self, dimension: int) -> None:
        if self._client.collection_exists(self.collection):
            self._release_local_storage()
            self._client.delete_collection(self.collection)
        self._client.create_collection(
            self.collection,
            vectors_config={
                DENSE_VECTOR: models.VectorParams(size=dimension, distance=models.Distance.COSINE)
            },
            sparse_vectors_config={
                SPARSE_VECTOR: models.SparseVectorParams(modifier=models.Modifier.IDF)
            },
        )
        if self.mode == "remote":
            self._client.create_payload_index(
                self.collection,
                field_name=TIER_FIELD,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )

    def _verify_point_count(self, expected: int) -> None:
        """Fail loudly if the rebuilt collection holds anything but the new chunks."""
        points = self._client.count(self.collection, exact=True).count
        if points != expected:
            raise StoreError(f"rebuilt index holds {points} points, expected {expected}")

    def _release_local_storage(self) -> None:
        """Close the embedded collection's SQLite file before it is deleted.

        The embedded client's `delete_collection` removes the collection directory with
        errors ignored. Windows refuses to delete an open file, so without this the old
        points came back in the recreated collection (stale policy text, and a rebuild on
        every start). The client has no public way to close one collection, hence the
        private attribute; the on-disk tests fail if a client upgrade changes it.
        """
        if self.mode != "local":
            return
        local = getattr(self._client, "_client", None)
        collection = getattr(local, "collections", {}).get(self.collection)
        if collection is not None:
            collection.close()

    def _upsert(
        self,
        chunks: Sequence[Chunk],
        dense: Sequence[Sequence[float]],
        sparse: Sequence[SparseVector],
    ) -> None:
        if not len(chunks) == len(dense) == len(sparse):
            raise StoreError("embedder returned a different number of vectors than chunks")
        points = [
            models.PointStruct(
                id=point_id(chunk.chunk_id),
                vector={
                    DENSE_VECTOR: list(dense_vector),
                    SPARSE_VECTOR: models.SparseVector(
                        indices=sparse_vector.indices, values=sparse_vector.values
                    ),
                },
                payload=_payload(chunk),
            )
            for chunk, dense_vector, sparse_vector in zip(chunks, dense, sparse, strict=True)
        ]
        for start in range(0, len(points), _UPSERT_BATCH):
            self._client.upsert(
                self.collection, points=points[start : start + _UPSERT_BATCH], wait=True
            )

    # ------------------------------------------------------------------ search

    def search(
        self,
        *,
        dense: Sequence[float],
        sparse: SparseVector | None,
        limit: int,
        tier: str | None = None,
    ) -> Candidates:
        """Run the dense search and, when `sparse` is given and not empty, the lexical one.

        Both go out in one batch request. Sparse hits come back with their stored dense
        vector, so the caller can compute a cosine for a passage that only the lexical
        ranking found, without a second round trip.
        """
        query_filter = _tier_filter(tier)
        requests = [
            models.QueryRequest(
                query=list(dense),
                using=DENSE_VECTOR,
                filter=query_filter,
                limit=limit,
                with_payload=True,
            )
        ]
        if sparse is not None and not sparse.is_empty():
            requests.append(
                models.QueryRequest(
                    query=models.SparseVector(indices=sparse.indices, values=sparse.values),
                    using=SPARSE_VECTOR,
                    filter=query_filter,
                    limit=limit,
                    with_payload=True,
                    with_vector=[DENSE_VECTOR],
                )
            )
        try:
            with self._lock:
                responses = self._client.query_batch_points(self.collection, requests=requests)
            lists = [[_to_hit(point) for point in response.points] for response in responses]
        except Exception as exc:
            raise StoreError(f"search in {self.collection!r} failed: {exc}") from exc
        return Candidates(dense=lists[0], sparse=lists[1] if len(lists) > 1 else [])

    # ------------------------------------------------------------------ status

    def stats(self) -> StoreStats:
        try:
            with self._lock:
                if not self._client.collection_exists(self.collection):
                    return StoreStats(self.mode, self.collection, False, None, 0, None)
                info = self._client.get_collection(self.collection)
                points = self._client.count(self.collection, exact=True).count
        except Exception as exc:
            raise StoreError(f"could not read collection {self.collection!r}: {exc}") from exc
        return StoreStats(
            mode=self.mode,
            collection=self.collection,
            exists=True,
            status=str(getattr(info.status, "value", info.status)),
            points=int(points),
            manifest=IndexManifest.from_metadata(info.config.metadata),
        )

    def point_ids(self) -> list[str]:
        """Every point id in the collection (a few hundred at most for this corpus)."""
        ids: list[str] = []
        offset: models.ExtendedPointId | None = None
        try:
            with self._lock:
                while True:
                    records, offset = self._client.scroll(
                        self.collection,
                        limit=256,
                        offset=offset,
                        with_payload=False,
                        with_vectors=False,
                    )
                    ids.extend(str(record.id) for record in records)
                    if offset is None:
                        return ids
        except Exception as exc:
            raise StoreError(f"could not list points of {self.collection!r}: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            self._client.close()


def open_store(
    *,
    collection: str,
    url: str | None = None,
    api_key: str | None = None,
    path: Path | None = None,
    timeout_s: int = 10,
) -> PolicyStore:
    """Open the store for the configured mode: remote when `url` is set, else local, else memory."""
    try:
        if url:
            client = QdrantClient(url=url, api_key=api_key, timeout=timeout_s)
            return PolicyStore(client, collection=collection, mode="remote")
        if path is not None:
            path.mkdir(parents=True, exist_ok=True)
            return PolicyStore(QdrantClient(path=str(path)), collection=collection, mode="local")
        return PolicyStore(QdrantClient(location=":memory:"), collection=collection, mode="memory")
    except Exception as exc:
        hint = (
            " The embedded store allows one process per directory: stop the other process "
            "(API server or ingest), or point QDRANT_URL at a Qdrant server."
            if path is not None and not url and "already accessed" in str(exc)
            else ""
        )
        raise StoreError(f"could not open the vector store: {exc}.{hint}") from exc
