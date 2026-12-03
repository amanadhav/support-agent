"""SQLite session store: one JSON document per session, durable across restarts.

Uses only the standard library. Every operation opens a short-lived connection inside
`asyncio.to_thread`, which keeps the event loop free, needs no connection to close at
shutdown, and stays correct whichever worker thread runs the call. The per-session locks
are in-process, so run a single server process against one database file.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from app.contracts.domain import SessionState
from app.core.clock import utc_now

from .base import BaseSessionStore

logger = logging.getLogger(__name__)

_BUSY_TIMEOUT_SECONDS = 5.0
_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    updated_at REAL NOT NULL,
    state      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_updated_at ON sessions (updated_at);
"""


class SqliteSessionStore(BaseSessionStore):
    """See `app.sessions.base` for copy and expiry semantics."""

    def __init__(
        self,
        path: Path,
        *,
        ttl_seconds: float,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        super().__init__(ttl_seconds=ttl_seconds, now=now)
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=_BUSY_TIMEOUT_SECONDS)
        try:
            with connection:  # commit on success, roll back on error
                yield connection
        finally:
            connection.close()

    async def _read(self, session_id: str) -> SessionState | None:
        row = await asyncio.to_thread(self._select, session_id)
        if row is None:
            return None
        try:
            return SessionState.model_validate_json(row)
        except ValidationError:
            # Written by an incompatible version of the contract: unusable, so drop it
            # instead of failing every request for this session.
            logger.warning("dropping unreadable session", extra={"session_id": session_id})
            await self._remove(session_id)
            return None

    async def _write(self, state: SessionState) -> None:
        await asyncio.to_thread(
            self._upsert, state.session_id, state.updated_at.timestamp(), state.model_dump_json()
        )

    async def _remove(self, session_id: str) -> bool:
        return await asyncio.to_thread(self._delete, session_id) > 0

    async def _purge(self, cutoff: datetime) -> int:
        return await asyncio.to_thread(self._delete_older_than, cutoff.timestamp())

    def _select(self, session_id: str) -> str | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT state FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return None if row is None else row[0]

    def _upsert(self, session_id: str, updated_at: float, state: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO sessions (session_id, updated_at, state) VALUES (?, ?, ?) "
                "ON CONFLICT (session_id) DO UPDATE SET "
                "updated_at = excluded.updated_at, state = excluded.state",
                (session_id, updated_at, state),
            )

    def _delete(self, session_id: str) -> int:
        with self._connection() as connection:
            return connection.execute(
                "DELETE FROM sessions WHERE session_id = ?", (session_id,)
            ).rowcount

    def _delete_older_than(self, cutoff: float) -> int:
        with self._connection() as connection:
            return connection.execute(
                "DELETE FROM sessions WHERE updated_at < ?", (cutoff,)
            ).rowcount
