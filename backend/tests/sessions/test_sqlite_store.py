from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from app.contracts.domain import ChaosFlags, Message, TextBlock
from app.sessions import SqliteSessionStore

from .conftest import FakeClock


async def test_sessions_survive_a_restart(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "sessions.db"
    first_process = SqliteSessionStore(path, ttl_seconds=3600, now=clock)
    state = await first_process.create()
    state.history.append(Message(role="user", content=[TextBlock(text="remember me")]))
    state.chaos = ChaosFlags(tool_failure="once", sticky=True)
    state.turn_count = 4
    await first_process.save(state)

    second_process = SqliteSessionStore(path, ttl_seconds=3600, now=clock)

    assert await second_process.get(state.session_id) == state


async def test_expiry_still_applies_after_a_restart(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "sessions.db"
    session_id = (await SqliteSessionStore(path, ttl_seconds=60, now=clock).create()).session_id
    clock.advance(61)

    restarted = SqliteSessionStore(path, ttl_seconds=60, now=clock)

    assert await restarted.get(session_id) is None
    assert await restarted.purge_expired() == 0


async def test_database_directory_is_created(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "nested" / "data" / "sessions.db"

    store = SqliteSessionStore(path, ttl_seconds=60, now=clock)

    assert path.exists()
    assert await store.get((await store.create()).session_id) is not None


async def test_unreadable_row_is_dropped_instead_of_failing(
    tmp_path: Path, clock: FakeClock
) -> None:
    path = tmp_path / "sessions.db"
    store = SqliteSessionStore(path, ttl_seconds=60, now=clock)
    session_id = (await store.create()).session_id
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "UPDATE sessions SET state = ? WHERE session_id = ?",
            ('{"session_id": "from an older contract"}', session_id),
        )

    assert await store.get(session_id) is None
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)
