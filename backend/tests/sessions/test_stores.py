"""Behaviour every session store backend must share. Runs against memory and sqlite."""

from __future__ import annotations

import asyncio

import pytest

from app.contracts.domain import (
    Channel,
    CustomerContext,
    DisplayMessage,
    Message,
    TextBlock,
    Tier,
    ToolResultBlock,
    ToolUseBlock,
)
from app.contracts.interfaces import SessionStore

from .conftest import FakeClock, StoreFactory


async def test_stores_implement_the_protocol(make_store: StoreFactory) -> None:
    assert isinstance(make_store(), SessionStore)


async def test_create_returns_a_fresh_stored_session(
    make_store: StoreFactory, clock: FakeClock
) -> None:
    store = make_store()

    first, second = await store.create(), await store.create()

    assert first.session_id.startswith("sess_") and first.session_id != second.session_id
    assert first.created_at == first.updated_at == clock.now
    assert first.turn_count == 0 and first.history == [] and first.transcript == []
    assert await store.get(first.session_id) == first


async def test_get_unknown_session_returns_none(make_store: StoreFactory) -> None:
    assert await make_store().get("sess_missing") is None


async def test_get_returns_a_private_copy_until_saved(make_store: StoreFactory) -> None:
    store = make_store()
    session_id = (await store.create()).session_id

    working = await store.get(session_id)
    assert working is not None
    working.turn_count = 3
    working.history.append(Message(role="user", content=[TextBlock(text="hello")]))

    untouched = await store.get(session_id)
    assert untouched is not None and untouched.turn_count == 0 and untouched.history == []

    await store.save(working)

    saved = await store.get(session_id)
    assert saved is not None and saved.turn_count == 3
    assert saved.history == [Message(role="user", content=[TextBlock(text="hello")])]


async def test_save_stores_a_copy_of_the_state(make_store: StoreFactory) -> None:
    store = make_store()
    state = await store.create()

    state.turn_count = 1
    await store.save(state)
    state.turn_count = 99
    state.history.append(Message(role="user", content=[TextBlock(text="not saved")]))

    stored = await store.get(state.session_id)
    assert stored is not None and stored.turn_count == 1 and stored.history == []


async def test_save_stamps_updated_at(make_store: StoreFactory, clock: FakeClock) -> None:
    store = make_store()
    state = await store.create()
    created_at = clock.now

    clock.advance(30)
    await store.save(state)

    stored = await store.get(state.session_id)
    assert stored is not None
    assert stored.created_at == created_at
    assert stored.updated_at == state.updated_at == clock.now


async def test_state_round_trips_with_every_kind_of_content(make_store: StoreFactory) -> None:
    store = make_store()
    state = await store.create()
    state.customer = CustomerContext(
        customer_id="cus_bob", name="Bob Tran", email="bob@startup.example", tier=Tier.PRO
    )
    state.history = [
        Message(role="user", content=[TextBlock(text="Where is my refund?")]),
        Message(
            role="assistant",
            content=[ToolUseBlock(id="tu_1", name="get_subscription", input={"id": "cus_bob"})],
        ),
        Message(role="user", content=[ToolResultBlock(tool_use_id="tu_1", content='{"ok": 1}')]),
    ]
    state.transcript = [
        DisplayMessage(
            id="msg_1",
            role="user",
            text="Where is my refund?",
            channel=Channel.VOICE,
            turn_id="turn_1",
            created_at=state.created_at,
        )
    ]

    await store.save(state)

    assert await store.get(state.session_id) == state


async def test_get_or_create_reuses_a_known_session(make_store: StoreFactory) -> None:
    store = make_store()
    existing = await store.create()

    state, created = await store.get_or_create(existing.session_id)

    assert (state, created) == (existing, False)


@pytest.mark.parametrize("requested", [None, "sess_unknown", "../../etc/passwd"])
async def test_get_or_create_never_adopts_a_client_chosen_id(
    make_store: StoreFactory, requested: str | None
) -> None:
    store = make_store()

    state, created = await store.get_or_create(requested)

    assert created is True
    assert state.session_id.startswith("sess_") and state.session_id != requested
    assert await store.get(state.session_id) == state


async def test_delete_removes_the_session(make_store: StoreFactory) -> None:
    store = make_store()
    session_id = (await store.create()).session_id

    assert await store.delete(session_id) is True
    assert await store.get(session_id) is None
    assert await store.delete(session_id) is False


async def test_session_expires_after_the_ttl(make_store: StoreFactory, clock: FakeClock) -> None:
    store = make_store(ttl_seconds=60)
    session_id = (await store.create()).session_id

    clock.advance(60)
    assert await store.get(session_id) is not None

    clock.advance(1)
    assert await store.get(session_id) is None
    assert await store.delete(session_id) is False
    state, created = await store.get_or_create(session_id)
    assert created is True and state.session_id != session_id


async def test_saving_extends_the_lifetime_but_reading_does_not(
    make_store: StoreFactory, clock: FakeClock
) -> None:
    store = make_store(ttl_seconds=60)
    saved = await store.create()
    only_read = await store.create()

    clock.advance(40)
    await store.save(saved)
    assert await store.get(only_read.session_id) is not None
    clock.advance(40)

    assert await store.get(saved.session_id) is not None
    assert await store.get(only_read.session_id) is None


async def test_purge_expired_removes_only_dead_sessions(
    make_store: StoreFactory, clock: FakeClock
) -> None:
    store = make_store(ttl_seconds=60)
    await store.create()
    await store.create()
    clock.advance(50)
    alive = await store.create()
    clock.advance(20)

    assert await store.purge_expired() == 2
    assert await store.purge_expired() == 0
    assert await store.get(alive.session_id) is not None


async def test_creating_sessions_purges_expired_ones_in_passing(
    make_store: StoreFactory, clock: FakeClock
) -> None:
    store = make_store(ttl_seconds=60)
    await store.create()
    await store.create()
    clock.advance(61)

    await store.create()

    assert await store.purge_expired() == 0


async def test_lock_serialises_concurrent_turns_on_one_session(make_store: StoreFactory) -> None:
    store = make_store()
    session_id = (await store.create()).session_id
    inside = 0
    overlaps = 0

    async def turn() -> None:
        nonlocal inside, overlaps
        async with store.lock(session_id):
            inside += 1
            overlaps += inside > 1
            state = await store.get(session_id)
            assert state is not None
            await asyncio.sleep(0)  # give the other turns every chance to interleave
            state.turn_count += 1
            await store.save(state)
            inside -= 1

    await asyncio.gather(*(turn() for _ in range(5)))

    final = await store.get(session_id)
    assert final is not None and final.turn_count == 5
    assert overlaps == 0


async def test_lock_does_not_block_other_sessions(make_store: StoreFactory) -> None:
    store = make_store()

    async with store.lock("sess_a"):
        async with asyncio.timeout(1):
            async with store.lock("sess_b"):
                pass


async def test_lock_is_released_when_the_turn_fails(make_store: StoreFactory) -> None:
    store = make_store()

    with pytest.raises(RuntimeError):
        async with store.lock("sess_a"):
            raise RuntimeError("turn crashed")

    async with asyncio.timeout(1):
        async with store.lock("sess_a"):
            pass


def test_ttl_must_be_positive(make_store: StoreFactory) -> None:
    with pytest.raises(ValueError, match="ttl_seconds"):
        make_store(ttl_seconds=0)
