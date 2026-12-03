"""Resilience policy values and the retry backoff schedule."""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class ResiliencePolicy:
    """Everything the gateway needs to decide how long to wait and how often to retry."""

    first_token_timeout_s: float = 20.0
    stream_idle_timeout_s: float = 20.0
    total_timeout_s: float = 90.0
    max_retries: int = 2
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 8.0
    breaker_failure_threshold: int = 5
    breaker_cooldown_s: float = 30.0
    chaos_timeout_delay_s: float = 0.4

    def backoff_s(
        self, retry_number: int, *, retry_after_s: float | None, rng: random.Random
    ) -> float:
        """Delay before retry `retry_number` (1-based) on the same target.

        A server-provided retry-after wins, capped so one call never sleeps unbounded.
        Otherwise exponential backoff with full jitter: uniform between zero and the
        exponential ceiling, which spreads retries from concurrent callers apart.
        """
        if retry_after_s is not None:
            return min(max(retry_after_s, 0.0), self.backoff_cap_s)
        ceiling = min(self.backoff_cap_s, self.backoff_base_s * 2 ** (retry_number - 1))
        return rng.uniform(0.0, ceiling)
