"""The per-session limit on wrong PIN attempts."""

from __future__ import annotations

from collections import OrderedDict

from . import facts


class PinAttemptTracker:
    """Counts wrong PIN attempts per session and locks PIN verification at the limit.

    The count never resets within a session, not even after a correct PIN. Otherwise a
    caller could verify their own account between guesses at somebody else's two digits.
    It lives in process memory because the frozen SessionState contract has no field for
    it. The map is bounded, and the sessions that failed longest ago are dropped first.
    """

    def __init__(
        self, max_attempts: int = facts.PIN_MAX_ATTEMPTS, max_sessions: int = 10_000
    ) -> None:
        self._max_attempts = max_attempts
        self._max_sessions = max_sessions
        self._failures: OrderedDict[str, int] = OrderedDict()

    def remaining(self, session_id: str) -> int:
        return max(0, self._max_attempts - self._failures.get(session_id, 0))

    def is_locked(self, session_id: str) -> bool:
        return self.remaining(session_id) == 0

    def record_failure(self, session_id: str) -> int:
        """Count one wrong attempt and return how many attempts remain."""
        self._failures[session_id] = self._failures.get(session_id, 0) + 1
        self._failures.move_to_end(session_id)
        while len(self._failures) > self._max_sessions:
            self._failures.popitem(last=False)
        return self.remaining(session_id)

    def clear(self) -> None:
        self._failures.clear()
