from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.sessions import InMemorySessionStore, SqliteSessionStore
from app.sessions.base import BaseSessionStore

StoreFactory = Callable[..., BaseSessionStore]


class FakeClock:
    """A wall clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(params=["memory", "sqlite"])
def make_store(request: pytest.FixtureRequest, tmp_path: Path, clock: FakeClock) -> StoreFactory:
    """Build a store of the parametrised backend. Both must behave identically."""

    def build(ttl_seconds: float = 3600) -> BaseSessionStore:
        if request.param == "sqlite":
            return SqliteSessionStore(tmp_path / "sessions.db", ttl_seconds=ttl_seconds, now=clock)
        return InMemorySessionStore(ttl_seconds=ttl_seconds, now=clock)

    return build
