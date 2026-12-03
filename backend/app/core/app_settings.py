"""Application settings: every variable under the APP_ prefix.

Covers the API surface (CORS, heartbeat), session storage, trace retention, the chaos
switch, and which agent runner serves turns. Feature modules keep their own settings
classes next to their code (see docs/ARCHITECTURE.md).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field, field_validator
from pydantic_settings import NoDecode, SettingsConfigDict

from .settings_base import BACKEND_DIR, ModuleSettings


def _split_commas(value: Any) -> Any:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


# NoDecode stops pydantic-settings from JSON-decoding the variable, so a plain
# "https://a.example,https://b.example" works without quoting.
CommaSeparated = Annotated[list[str], NoDecode, BeforeValidator(_split_commas)]


class AppSettings(ModuleSettings):
    model_config = SettingsConfigDict(env_prefix="APP_")

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    version: str = "0.1.0"

    cors_origins: CommaSeparated = ["http://localhost:3000"]
    heartbeat_seconds: float = Field(default=15.0, gt=0)

    session_backend: Literal["memory", "sqlite"] = "memory"
    session_ttl_seconds: int = Field(default=6 * 60 * 60, gt=0)
    sessions_db_path: Path = BACKEND_DIR / "data" / "sessions.db"
    trace_retention_per_session: int = Field(default=50, ge=1)

    chaos_enabled: bool = True

    runner: Literal["fixture", "agent"] = "fixture"
    # Multiplier applied to the recorded pauses between fixture events: 1.0 replays in real
    # time, 0.5 twice as fast, and 0 never sleeps (used by tests).
    fixture_speed: float = Field(default=1.0, ge=0)

    @field_validator("log_level")
    @classmethod
    def _known_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in logging.getLevelNamesMapping():
            raise ValueError(f"unknown log level {value!r}")
        return level
