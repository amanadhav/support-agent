"""Circuit breaker: stop calling a model that keeps failing, probe it again after a cooldown."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

BreakerState = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    """Counts consecutive failures of one upstream target.

    closed: calls flow. `failure_threshold` consecutive failures open the circuit.
    open: calls are refused until `cooldown_ms` has passed.
    half_open: exactly one probe call is admitted. Its success closes the circuit, its
    failure opens it again for a full cooldown.

    Not thread safe. The gateway runs on one event loop and never awaits between reading
    and updating breaker state.
    """

    def __init__(
        self, *, failure_threshold: int, cooldown_ms: float, clock: Callable[[], float]
    ) -> None:
        self._threshold = failure_threshold
        self._cooldown_ms = cooldown_ms
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._probing = False

    @property
    def state(self) -> BreakerState:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self._cooldown_ms:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        """True when a call may go out now. A true answer in half-open claims the probe slot."""
        state = self.state
        if state == "closed":
            return True
        if state == "open" or self._probing:
            return False
        self._probing = True
        return True

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._probing = False

    def record_failure(self) -> None:
        if self._opened_at is not None:
            # A failed probe, or a straggler that started before the circuit opened.
            self._trip()
            return
        self._failures += 1
        if self._failures >= self._threshold:
            self._trip()

    def release(self) -> None:
        """The admitted call ended without a verdict (the caller went away). Free the probe."""
        self._probing = False

    def _trip(self) -> None:
        self._opened_at = self._clock()
        self._failures = 0
        self._probing = False
