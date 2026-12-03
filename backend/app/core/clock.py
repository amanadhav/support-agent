"""Time helpers. Inject these where tests need a fake clock."""

from __future__ import annotations

import time
from datetime import UTC, datetime


def utc_now() -> datetime:
    return datetime.now(UTC)


def epoch_ms() -> float:
    return time.time() * 1000.0


def monotonic_ms() -> float:
    return time.perf_counter() * 1000.0
