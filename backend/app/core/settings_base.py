"""Base class for per-module settings.

Each module defines its own settings class next to its code:

    class RagSettings(ModuleSettings):
        model_config = SettingsConfigDict(env_prefix="RAG_")
        top_k: int = 5
        qdrant_url: str | None = Field(default=None, validation_alias="QDRANT_URL")

Values come from the process environment first, then from `.env` at the repo root, then
from `backend/.env`. Unprefixed vendor variables use `validation_alias`.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
ENV_FILES = (BACKEND_DIR / ".env", REPO_ROOT / ".env")  # later files win


class ModuleSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )
