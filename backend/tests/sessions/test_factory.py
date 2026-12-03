from __future__ import annotations

from pathlib import Path

from app.core.app_settings import AppSettings
from app.sessions import InMemorySessionStore, SqliteSessionStore, build_session_store


def test_memory_is_the_default_backend() -> None:
    store = build_session_store(AppSettings(_env_file=None, session_backend="memory"))

    assert isinstance(store, InMemorySessionStore)


async def test_sqlite_backend_uses_the_configured_path_and_ttl(tmp_path: Path) -> None:
    path = tmp_path / "data" / "sessions.db"
    settings = AppSettings(
        _env_file=None, session_backend="sqlite", sessions_db_path=path, session_ttl_seconds=120
    )

    store = build_session_store(settings)

    assert isinstance(store, SqliteSessionStore)
    session_id = (await store.create()).session_id
    reopened = build_session_store(settings)
    assert await reopened.get(session_id) is not None
