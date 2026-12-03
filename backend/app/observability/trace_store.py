"""In-process trace store with bounded memory."""

from __future__ import annotations

from collections import OrderedDict

from app.contracts.domain import Trace


class InMemoryTraceStore:
    """Keeps the newest traces per session, and the most recently active sessions.

    Both bounds exist because traces are large (prompt, passages, tool payloads) and the
    `TraceStore` protocol has no delete: the oldest trace of a full session and the least
    recently active session are evicted instead. A trace is a write-once record. The
    store keeps its own copy and hands that copy out, so treat what you read as
    read-only.
    """

    def __init__(self, *, max_per_session: int = 50, max_sessions: int = 1000) -> None:
        if max_per_session < 1 or max_sessions < 1:
            raise ValueError("max_per_session and max_sessions must be at least 1")
        self._max_per_session = max_per_session
        self._max_sessions = max_sessions
        self._by_session: OrderedDict[str, list[Trace]] = OrderedDict()  # least recent first
        self._by_turn: dict[str, Trace] = {}

    async def add(self, trace: Trace) -> None:
        """Store a trace as the newest of its session. Re-adding a turn replaces it."""
        stored = trace.model_copy(deep=True)
        self._discard(stored.turn_id)
        traces = self._by_session.setdefault(stored.session_id, [])
        self._by_session.move_to_end(stored.session_id)
        traces.append(stored)
        self._by_turn[stored.turn_id] = stored

        if len(traces) > self._max_per_session:
            self._discard(traces[0].turn_id)
        if len(self._by_session) > self._max_sessions:
            least_recent = next(iter(self._by_session))
            for old in list(self._by_session[least_recent]):
                self._discard(old.turn_id)

    async def list_for_session(self, session_id: str) -> list[Trace]:
        """Traces of one session, oldest first. Empty when the session has none."""
        return list(self._by_session.get(session_id, ()))

    async def get(self, turn_id: str) -> Trace | None:
        return self._by_turn.get(turn_id)

    def _discard(self, turn_id: str) -> None:
        trace = self._by_turn.pop(turn_id, None)
        if trace is None:
            return
        siblings = self._by_session[trace.session_id]
        siblings.remove(trace)
        if not siblings:
            del self._by_session[trace.session_id]
