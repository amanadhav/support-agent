"""Behaviour shared by every session store backend.

Copy semantics, identical for all backends:

* `get` and `get_or_create` return a private copy. The caller may mutate it freely and
  nothing is visible to other readers until `save` is called.
* `save` stores a copy and stamps `updated_at`, so later changes to the object that was
  passed in are not persisted either.

A turn therefore works on its own snapshot, a reader never sees a half-applied turn, and
a turn that crashes before `save` leaves the stored session untouched. The price is that
read-modify-write sequences must run under `lock(session_id)` to avoid lost updates.

Expiry: a session lives for `ttl_seconds` after its last `save`. Reads do not extend it.
An expired session behaves exactly like one that never existed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta

from app.contracts.domain import SessionState
from app.core.clock import utc_now
from app.core.ids import new_id

from .locks import KeyedLocks

_MAX_PURGE_INTERVAL = timedelta(minutes=5)


class BaseSessionStore(ABC):
    """Implements the SessionStore protocol on top of four storage primitives."""

    def __init__(self, *, ttl_seconds: float, now: Callable[[], datetime] = utc_now) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl = timedelta(seconds=ttl_seconds)
        self._now = now
        self._locks = KeyedLocks()
        self._purge_interval = min(self._ttl, _MAX_PURGE_INTERVAL)
        self._next_purge_at = now() + self._purge_interval

    async def create(self) -> SessionState:
        await self._purge_when_due()
        now = self._now()
        state = SessionState(session_id=new_id("sess"), created_at=now, updated_at=now)
        await self._write(state)
        return state

    async def get(self, session_id: str) -> SessionState | None:
        state = await self._read(session_id)
        if state is None:
            return None
        if state.updated_at < self._now() - self._ttl:
            # Purge instead of removing this id: the purge re-checks the age inside the
            # storage backend, so a session saved again since the read above survives.
            await self.purge_expired()
            return None
        return state

    async def get_or_create(self, session_id: str | None) -> tuple[SessionState, bool]:
        """Return (state, created).

        An unknown or expired id yields a new session under a new server-generated id:
        clients never choose session ids, they adopt the one the server reports.
        """
        if session_id is not None:
            state = await self.get(session_id)
            if state is not None:
                return state, False
        return await self.create(), True

    async def save(self, state: SessionState) -> None:
        state.updated_at = self._now()
        await self._write(state)

    async def delete(self, session_id: str) -> bool:
        """Remove a session. Returns False when it did not exist or had already expired."""
        if await self.get(session_id) is None:
            return False
        return await self._remove(session_id)

    def lock(self, session_id: str) -> AbstractAsyncContextManager[None]:
        """Serialise turns on one session. Per process, not reentrant."""
        return self._locks.hold(session_id)

    async def purge_expired(self) -> int:
        """Drop every expired session now. Returns how many were removed."""
        return await self._purge(self._now() - self._ttl)

    async def _purge_when_due(self) -> None:
        # Creating a session is the only way the store grows, so purging here, at most
        # once per interval, bounds the number of dead sessions without a background task.
        now = self._now()
        if now >= self._next_purge_at:
            self._next_purge_at = now + self._purge_interval
            await self.purge_expired()

    @abstractmethod
    async def _read(self, session_id: str) -> SessionState | None:
        """Return a private copy of the stored state, expired or not."""

    @abstractmethod
    async def _write(self, state: SessionState) -> None:
        """Insert or replace the stored state with a copy of `state`."""

    @abstractmethod
    async def _remove(self, session_id: str) -> bool:
        """Delete the stored state. Returns whether it existed."""

    @abstractmethod
    async def _purge(self, cutoff: datetime) -> int:
        """Delete every state last saved before `cutoff`. Returns the number removed."""
