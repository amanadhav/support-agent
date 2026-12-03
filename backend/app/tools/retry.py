"""Retry policy for transient upstream failures: capped exponential backoff with jitter."""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int
    backoff_ms: int
    backoff_max_ms: int

    @property
    def max_attempts(self) -> int:
        return self.max_retries + 1

    def delay_s(self, failed_attempt: int, rng: random.Random) -> float:
        """Seconds to wait after the given attempt (1-based) failed.

        The ceiling doubles per attempt up to the cap. The actual delay is drawn from the
        upper half of it, so retries from concurrent sessions spread out without any of
        them retrying instantly.
        """
        doubled_ms = self.backoff_ms * 2.0 ** (failed_attempt - 1)
        ceiling_ms = min(float(self.backoff_max_ms), doubled_ms)
        return ceiling_ms * rng.uniform(0.5, 1.0) / 1000.0
