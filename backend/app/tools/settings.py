"""Settings for the tool layer. Environment prefix: TOOLS_."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from app.core.settings_base import ModuleSettings


class ToolsSettings(ModuleSettings):
    model_config = SettingsConfigDict(env_prefix="TOOLS_")

    # Simulated upstream latency per call, so the UI timeline looks like real systems.
    latency_ms: int = Field(default=250, ge=0, le=10_000)
    # Fraction of latency_ms the simulated latency may vary by, in both directions.
    latency_jitter: float = Field(default=0.3, ge=0.0, le=1.0)
    # Retries after the first attempt for transient upstream failures.
    max_retries: int = Field(default=2, ge=0, le=5)
    # Backoff before the first retry. It doubles per retry up to retry_backoff_max_ms.
    retry_backoff_ms: int = Field(default=200, ge=0, le=10_000)
    retry_backoff_max_ms: int = Field(default=2_000, ge=0, le=30_000)
    # Budget for one attempt of one tool. 0 disables the timeout.
    attempt_timeout_ms: int = Field(default=10_000, ge=0, le=120_000)
    # How long a proposed action waits for the customer's confirmation.
    confirmation_ttl_s: int = Field(default=600, ge=1, le=86_400)
    # Passages search_tier_docs hands back to the model, and how much of each.
    docs_top_k: int = Field(default=4, ge=1, le=20)
    docs_passage_chars: int = Field(default=600, ge=80, le=4_000)
