from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.contracts.domain import Channel, Trace
from app.contracts.interfaces import TraceStore
from app.observability import InMemoryTraceStore


def trace(turn_id: str, session_id: str = "sess_1", **overrides: object) -> Trace:
    return Trace(
        turn_id=turn_id,
        session_id=session_id,
        channel=Channel.CHAT,
        status="completed",
        started_at=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
        user_text="hello",
        **overrides,
    )


async def turn_ids(store: InMemoryTraceStore, session_id: str) -> list[str]:
    return [stored.turn_id for stored in await store.list_for_session(session_id)]


def test_store_implements_the_protocol() -> None:
    assert isinstance(InMemoryTraceStore(), TraceStore)


async def test_traces_are_listed_per_session_oldest_first() -> None:
    store = InMemoryTraceStore()
    await store.add(trace("turn_1"))
    await store.add(trace("turn_x", "sess_2"))
    await store.add(trace("turn_2"))

    assert await turn_ids(store, "sess_1") == ["turn_1", "turn_2"]
    assert await turn_ids(store, "sess_2") == ["turn_x"]
    assert await store.list_for_session("sess_unknown") == []


async def test_get_finds_a_trace_by_turn_id() -> None:
    store = InMemoryTraceStore()
    await store.add(trace("turn_1", assistant_text="Yes."))

    found = await store.get("turn_1")

    assert found is not None and found.assistant_text == "Yes."
    assert await store.get("turn_missing") is None


async def test_store_keeps_its_own_copy_of_the_trace() -> None:
    store = InMemoryTraceStore()
    original = trace("turn_1", assistant_text="Yes.")
    await store.add(original)

    original.assistant_text = "changed after the fact"

    found = await store.get("turn_1")
    assert found is not None and found.assistant_text == "Yes."


async def test_oldest_trace_of_a_full_session_is_evicted() -> None:
    store = InMemoryTraceStore(max_per_session=2)
    for index in range(1, 5):
        await store.add(trace(f"turn_{index}"))

    assert await turn_ids(store, "sess_1") == ["turn_3", "turn_4"]
    assert await store.get("turn_1") is None and await store.get("turn_2") is None
    assert await store.get("turn_4") is not None


async def test_per_session_bound_does_not_affect_other_sessions() -> None:
    store = InMemoryTraceStore(max_per_session=1)
    await store.add(trace("turn_a", "sess_a"))
    await store.add(trace("turn_b", "sess_b"))

    assert await store.get("turn_a") is not None and await store.get("turn_b") is not None


async def test_least_recently_active_session_is_evicted_when_sessions_are_full() -> None:
    store = InMemoryTraceStore(max_sessions=2)
    await store.add(trace("turn_a1", "sess_a"))
    await store.add(trace("turn_b1", "sess_b"))
    await store.add(trace("turn_a2", "sess_a"))  # sess_a is active again, sess_b is now oldest
    await store.add(trace("turn_c1", "sess_c"))

    assert await store.list_for_session("sess_b") == []
    assert await store.get("turn_b1") is None
    assert await turn_ids(store, "sess_a") == ["turn_a1", "turn_a2"]
    assert await turn_ids(store, "sess_c") == ["turn_c1"]


async def test_adding_the_same_turn_again_replaces_it() -> None:
    store = InMemoryTraceStore(max_per_session=2)
    await store.add(trace("turn_1", assistant_text="draft"))
    await store.add(trace("turn_2"))
    await store.add(trace("turn_1", assistant_text="final"))

    assert await turn_ids(store, "sess_1") == ["turn_2", "turn_1"]
    found = await store.get("turn_1")
    assert found is not None and found.assistant_text == "final"


@pytest.mark.parametrize("bounds", [{"max_per_session": 0}, {"max_sessions": 0}])
def test_bounds_must_be_positive(bounds: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        InMemoryTraceStore(**bounds)
