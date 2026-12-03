"""Dense embedders behind one small protocol.

* FastEmbedEmbedder (default): BAAI/bge-small-en-v1.5 as a quantised ONNX model through
  fastembed. 384 dimensions, about 67 MB, CPU only, no API key. Small enough for a free
  container and fast enough to embed one query per turn before any model tokens are spent.
* HashingEmbedder: deterministic feature hashing over word stems, word bigrams, and
  character n-grams. No model and no network, so tests and CI exercise the real retrieval
  pipeline offline. Its similarity is lexical, so it ships with its own thresholds.
* OpenAIEmbedder: hosted embeddings for deployments that prefer them.

Query and passage modes. Retrieval models are trained asymmetrically: a short question and
the passage that answers it are encoded differently. Passages are always embedded as is.
For queries, the BGE v1.5 models define an instruction prefix ("Represent this sentence for
searching relevant passages: "). fastembed's `query_embed` does not add it for these
models, so the default for each model lives in QUERY_INSTRUCTIONS and is applied here.
evals/report.md measures both settings on this corpus: the instruction slightly lowers
ranking quality and the in-scope versus out-of-scope separation, which matches the model
card's note that v1.5 no longer depends on it, so the bge-small default is no prefix. E5
models, which do require "query: " and "passage: " prefixes, are configured the same way.

The lexical side of hybrid search is in sparse.py.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .sparse import raw_tokens, tokenize

BGE_QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "

# model name -> (query prefix, passage prefix). Models not listed use no prefix.
QUERY_INSTRUCTIONS: dict[str, tuple[str, str]] = {
    "BAAI/bge-small-en-v1.5": ("", ""),
    "BAAI/bge-base-en-v1.5": ("", ""),
    "BAAI/bge-large-en-v1.5": ("", ""),
    "intfloat/multilingual-e5-large": ("query: ", "passage: "),
}

OPENAI_DIMENSIONS: dict[str, int] = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}


class EmbeddingError(RuntimeError):
    """The embedding model could not be loaded or called."""


@runtime_checkable
class Embedder(Protocol):
    provider: str  # "fastembed", "hash", or "openai"
    model: str

    @property
    def dimension(self) -> int: ...

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed corpus passages, in order."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed one search query."""
        ...


def embedder_key(embedder: Embedder) -> str:
    """Identity used for threshold presets and the index fingerprint."""
    return f"{embedder.provider}:{embedder.model}"


def _batches(items: Sequence[str], size: int) -> Iterator[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


# --------------------------------------------------------------------------- fastembed


class FastEmbedEmbedder:
    provider = "fastembed"

    def __init__(
        self,
        model: str = "BAAI/bge-small-en-v1.5",
        *,
        cache_dir: Path | None = None,
        query_instruction: str | None = None,
    ) -> None:
        """`query_instruction=None` uses the model's default from QUERY_INSTRUCTIONS."""
        # Imported here: fastembed pulls in onnxruntime, which the offline paths never need.
        from fastembed import TextEmbedding

        default_query, self._passage_prefix = QUERY_INSTRUCTIONS.get(model, ("", ""))
        self._query_prefix = default_query if query_instruction is None else query_instruction
        self.model = model
        try:
            self._model = TextEmbedding(
                model_name=model, cache_dir=str(cache_dir) if cache_dir else None
            )
            self._dimension = int(self._model.embedding_size)
        except Exception as exc:
            raise EmbeddingError(f"could not load embedding model {model!r}: {exc}") from exc

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        prefixed = [self._passage_prefix + text for text in texts]
        try:
            return [vector.tolist() for vector in self._model.passage_embed(prefixed)]
        except Exception as exc:
            raise EmbeddingError(f"embedding {len(texts)} passage(s) failed: {exc}") from exc

    def embed_query(self, text: str) -> list[float]:
        try:
            return next(iter(self._model.query_embed(self._query_prefix + text))).tolist()
        except Exception as exc:
            raise EmbeddingError(f"embedding the query failed: {exc}") from exc

    def token_count(self, texts: Sequence[str]) -> list[int]:
        """Model tokens per text, used by the evals to check nothing exceeds the input size."""
        return [int(self._model.token_count([text])) for text in texts]


# --------------------------------------------------------------------------- hashing


class HashingEmbedder:
    """Deterministic lexical embedding for tests and offline runs.

    Features: stemmed content words, adjacent word pairs, and character 3 to 5-grams of
    each word (so small spelling differences still overlap). Each feature is hashed to a
    signed bucket, counts are dampened with 1 + ln(count), and the vector is L2 normalised
    so the dot product is a cosine.
    """

    provider = "hash"
    model = "hashing-v1"

    _WORD_WEIGHT = 1.0
    _BIGRAM_WEIGHT = 0.7
    _NGRAM_WEIGHT = 0.3

    def __init__(self, dimension: int = 1024) -> None:
        if dimension < 16:
            raise ValueError("dimension must be at least 16")
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _features(self, text: str) -> Counter[tuple[str, float]]:
        features: Counter[tuple[str, float]] = Counter()
        words = tokenize(text)
        for word in words:
            features[(f"w:{word}", self._WORD_WEIGHT)] += 1
        for left, right in zip(words, words[1:], strict=False):
            features[(f"b:{left} {right}", self._BIGRAM_WEIGHT)] += 1
        for token in raw_tokens(text):
            padded = f"<{token}>"
            for size in (3, 4, 5):
                for start in range(len(padded) - size + 1):
                    features[(f"c:{padded[start : start + size]}", self._NGRAM_WEIGHT)] += 1
        return features

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for (feature, weight), count in self._features(text).items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self._dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[bucket] += sign * weight * (1.0 + math.log(count))
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector] if norm else vector


# --------------------------------------------------------------------------- openai


class OpenAIEmbedder:
    provider = "openai"

    def __init__(
        self,
        model: str = "text-embedding-3-small",
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 15.0,
        batch_size: int = 128,
        client: Any | None = None,
    ) -> None:
        """`client` is injectable so tests never construct a network client."""
        if client is None:
            if not api_key:
                raise EmbeddingError(
                    "OPENAI_API_KEY is required for the openai embeddings provider"
                )
            from openai import OpenAI

            client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s, max_retries=2)
        self._client = client
        self._batch_size = batch_size
        self._dimension = OPENAI_DIMENSIONS.get(model)
        self.model = model

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            # Unknown model (for example behind OPENAI_BASE_URL): measure it once.
            self._dimension = len(self.embed_query("dimension probe"))
        return self._dimension

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for batch in _batches(list(texts), self._batch_size):
            try:
                response = self._client.embeddings.create(
                    model=self.model, input=list(batch), encoding_format="float"
                )
            except Exception as exc:
                raise EmbeddingError(f"OpenAI embeddings request failed: {exc}") from exc
            ordered = sorted(response.data, key=lambda item: item.index)
            if len(ordered) != len(batch):
                raise EmbeddingError(
                    f"OpenAI returned {len(ordered)} embeddings for {len(batch)} inputs"
                )
            vectors.extend([float(value) for value in item.embedding] for item in ordered)
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_passages([text])[0]
