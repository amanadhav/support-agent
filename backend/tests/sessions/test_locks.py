from __future__ import annotations

import asyncio

from app.sessions.locks import KeyedLocks


async def test_waiters_run_one_at_a_time_in_arrival_order() -> None:
    locks = KeyedLocks()
    order: list[str] = []

    async def worker(name: str) -> None:
        async with locks.hold("sess_1"):
            order.append(f"{name} in")
            await asyncio.sleep(0)
            order.append(f"{name} out")

    await asyncio.gather(worker("a"), worker("b"), worker("c"))

    assert order == ["a in", "a out", "b in", "b out", "c in", "c out"]


async def test_entries_are_dropped_once_nobody_uses_them() -> None:
    locks = KeyedLocks()
    release = asyncio.Event()

    async def holder() -> None:
        async with locks.hold("sess_1"):
            await release.wait()

    tasks = [asyncio.create_task(holder()) for _ in range(2)]
    await asyncio.sleep(0)
    assert len(locks) == 1

    release.set()
    await asyncio.gather(*tasks)

    assert len(locks) == 0


async def test_cancelled_waiter_does_not_leak_or_block_the_lock() -> None:
    locks = KeyedLocks()

    async with locks.hold("sess_1"):
        waiter = asyncio.create_task(locks.hold("sess_1").__aenter__())
        await asyncio.sleep(0)
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        assert len(locks) == 1

    assert len(locks) == 0
    async with asyncio.timeout(1):
        async with locks.hold("sess_1"):
            pass
