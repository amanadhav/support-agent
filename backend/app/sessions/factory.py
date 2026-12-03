"""Pick the session store backend from settings."""

from __future__ import annotations

from app.contracts.interfaces import SessionStore
from app.core.app_settings import AppSettings

from .memory import InMemorySessionStore
from .sqlite import SqliteSessionStore


def build_session_store(settings: AppSettings) -> SessionStore:
    if settings.session_backend == "sqlite":
        return SqliteSessionStore(
            settings.sessions_db_path, ttl_seconds=settings.session_ttl_seconds
        )
    return InMemorySessionStore(ttl_seconds=settings.session_ttl_seconds)
