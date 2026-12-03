"""Configuration for the retrieval engine.

Every value is read from the environment with the `RAG_` prefix (for example
`RAG_TOP_K=8`). The Qdrant and OpenAI connection values use their standard vendor names
without a prefix. Defaults give a fully local setup: the bge-small ONNX model through
fastembed and an embedded Qdrant collection on disk, so nothing needs a key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import SettingsConfigDict

from app.core.settings_base import BACKEND_DIR, ModuleSettings

EmbeddingsProvider = Literal["fastembed", "hash", "openai"]
RetrievalStrategy = Literal["hybrid", "dense"]

DEFAULT_EMBEDDING_MODELS: dict[str, str] = {
    "fastembed": "BAAI/bge-small-en-v1.5",
    "hash": "hashing-v1",
    "openai": "text-embedding-3-small",
}


class RagSettings(ModuleSettings):
    model_config = SettingsConfigDict(env_prefix="RAG_")

    # Embeddings
    embeddings_provider: EmbeddingsProvider = "fastembed"
    embedding_model: str | None = Field(
        default=None, description="Model name. Defaults to the provider's standard model."
    )
    embedding_cache_dir: Path | None = Field(
        default=None, description="Where fastembed keeps downloaded models. Default: its own."
    )

    # Corpus and chunking (sizes are in words, see app/rag/chunking.py)
    policies_dir: Path = BACKEND_DIR / "data" / "policies"
    chunk_size: int = Field(default=200, ge=40, le=400)
    chunk_overlap: int = Field(default=36, ge=0)

    # Vector store. A URL selects a remote server, otherwise the embedded on-disk store is used.
    qdrant_path: Path = BACKEND_DIR / "data" / "qdrant"
    qdrant_collection: str = Field(default="nimbus_policies", min_length=1)
    qdrant_url: str | None = Field(default=None, validation_alias="QDRANT_URL")
    qdrant_api_key: SecretStr | None = Field(default=None, validation_alias="QDRANT_API_KEY")
    qdrant_timeout_s: int = Field(default=10, ge=1)

    # Retrieval
    strategy: RetrievalStrategy = "hybrid"
    top_k: int = Field(default=5, ge=1, le=50)
    candidates: int = Field(
        default=20, ge=1, le=200, description="Depth of each ranked list before fusion."
    )
    rrf_k: int = Field(default=5, ge=1)
    sparse_weight: float = Field(
        default=0.5, ge=0.0, le=4.0, description="Weight of the lexical list in fusion."
    )

    # Confidence. None means: use the preset calibrated for the embedder.
    high_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    low_threshold: float | None = Field(default=None, ge=0.0, le=1.0)

    # Only read when embeddings_provider is "openai".
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.chunk_overlap >= self.chunk_size // 2:
            raise ValueError(
                "RAG_CHUNK_OVERLAP must be less than half of RAG_CHUNK_SIZE, "
                f"got {self.chunk_overlap} and {self.chunk_size}"
            )
        if (
            self.high_threshold is not None
            and self.low_threshold is not None
            and self.low_threshold >= self.high_threshold
        ):
            raise ValueError("RAG_LOW_THRESHOLD must be lower than RAG_HIGH_THRESHOLD")
        return self

    @property
    def resolved_embedding_model(self) -> str:
        return self.embedding_model or DEFAULT_EMBEDDING_MODELS[self.embeddings_provider]
