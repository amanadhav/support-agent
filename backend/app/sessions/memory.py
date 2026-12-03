"""In-process session store. The default: fast, and gone when the process exits."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from app.contracts.domain import SessionState
from app.core.clock import utc_now

from .base import BaseSessionStore


class InMemorySessionStore(BaseSessionStore):
    """Keeps sessions in a dict. See `app.sessions.base` for copy and expiry semantics."""

    def __init__(self, *, ttl_seconds: float, now: Callable[[], datetime] = utc_now) -> None:
        super().__init__(ttl_seconds=ttl_seconds, now=now)
        self._sessions: dict[str, SessionState] = {}

    async def _read(self, session_id: str) -> SessionState | None:
        state = self._sessions.get(session_id)
        return None if state is None else state.model_copy(deep=True)

    async def _write(self, state: SessionState) -> None:
        self._sessions[state.session_id] = state.model_copy(deep=True)

    async def _remove(self, session_id: str) -> bool:
        return self._sessions.pop(session_id, None) is not None

    async def _purge(self, cutoff: datetime) -> int:
        expired = [sid for sid, state in self._sessions.items() if state.updated_at < cutoff]
        for session_id in expired:
            del self._sessions[session_id]
        return len(expired)
