"""Test doubles and a small harness for the tool layer tests.

Everything runs offline and instantly: time is a fake clock, sleeps are recorded instead of
awaited, and randomness is seeded.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.contracts.domain import (
    ChaosFlags,
    Confidence,
    ConfidenceBand,
    RetrievalResult,
    RetrievedChunk,
    SessionState,
    Tier,
)
from app.contracts.interfaces import Retriever, ToolContext, ToolResult
from app.tools.crm import MockCrm
from app.tools.registry import CrmToolRegistry
from app.tools.settings import ToolsSettings

NOW = datetime(2026, 12, 2, 17, 0, tzinfo=UTC)

EMAILS = {
    "cus_alice": "alice@acme.example",
    "cus_bob": "bob@startup.example",
    "cus_carol": "carol@freelance.example",
    "cus_dan": "dan@pastdue.example",
    "cus_erin": "erin@globex.example",
    "cus_frank": "frank@studio.example",
}
PINS = {
    "cus_alice": "42",
    "cus_bob": "17",
    "cus_carol": "88",
    "cus_dan": "05",
    "cus_erin": "60",
    "cus_frank": "31",
}
CUSTOMER_IDS = tuple(EMAILS)


class FakeClock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeTime:
    """A monotonic timer in milliseconds and a sleep that only moves it forward."""

    def __init__(self) -> None:
        self.ms = 0.0
        self.sleeps: list[float] = []

    def timer(self) -> float:
        return self.ms

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.ms += seconds * 1000.0


class ProgressLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, float | None]] = []

    async def __call__(self, message: str, pct: float | None = None) -> None:
        self.events.append((message, pct))

    @property
    def messages(self) -> list[str]:
        return [message for message, _ in self.events]


class FakeRetriever:
    """Returns canned passages and records how it was called."""

    def __init__(
        self,
        band: ConfidenceBand = ConfidenceBand.HIGH,
        *,
        error: Exception | None = None,
        texts: tuple[str, ...] = ("Duplicate charges are refunded in full within 90 days.",),
    ) -> None:
        self.band = band
        self.error = error
        self.texts = texts
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        query: str,
        *,
        tier: Tier | None = None,
        top_k: int | None = None,
        chaos: ChaosFlags | None = None,
    ) -> RetrievalResult:
        self.calls.append({"query": query, "tier": tier, "top_k": top_k, "chaos": chaos})
        if self.error is not None:
            raise self.error
        hits = [
            RetrievedChunk(
                chunk_id=f"chunk-{index}",
                doc_id="refunds-and-cancellations",
                title="Refunds and cancellations",
                section=f"Section {index}",
                tier=tier.value if tier else "all",
                text=text,
                rank=index,
                score=1.0 / index,
                dense_score=0.8,
            )
            for index, text in enumerate(self.texts, start=1)
        ]
        return RetrievalResult(
            query=query,
            tier_filter=tier.value if tier else None,
            strategy="hybrid-rrf",
            hits=hits,
            confidence=Confidence(
                band=self.band, score=0.8, high_threshold=0.66, low_threshold=0.57
            ),
            latency_ms=3.0,
        )

    async def health(self) -> dict[str, Any]:
        return {"status": "ok"}


@dataclass
class Harness:
    """One session talking to one registry, with the plumbing a test would otherwise repeat."""

    registry: CrmToolRegistry
    clock: FakeClock
    time: FakeTime
    session: SessionState
    progress: ProgressLog = field(default_factory=ProgressLog)
    turn: int = 1

    @property
    def crm(self) -> MockCrm:
        """This conversation's CRM, the one every tool call of this session reads and changes."""
        return self.registry.crm_for(self.session.session_id)

    async def call(
        self,
        name: str,
        tool_input: Any,
        *,
        chaos: ChaosFlags | None = None,
        retriever: Retriever | None = None,
        confirmed_action_id: str | None = None,
    ) -> ToolResult:
        ctx = ToolContext(
            session=self.session,
            turn_index=self.turn,
            chaos=chaos or ChaosFlags(),
            retriever=retriever,
            progress=self.progress,
            confirmed_action_id=confirmed_action_id,
        )
        return await self.registry.execute(name, tool_input, ctx)

    async def verify(self, customer_id: str, *, pin: bool = False) -> ToolResult:
        tool_input = {"email": EMAILS[customer_id]}
        if pin:
            tool_input["pin_last2"] = PINS[customer_id]
        result = await self.call("verify_identity", tool_input)
        assert result.status == "ok" and result.data["verified"] is True
        return result

    async def act(
        self,
        action: str,
        customer_id: str,
        params: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> ToolResult:
        tool_input = {"action": action, "customer_id": customer_id, "params": params or {}}
        return await self.call("execute_action", tool_input, **kwargs)

    def next_turn(self) -> None:
        self.turn += 1

    def other_session(self, session_id: str = "sess_other") -> Harness:
        """A second conversation against the same registry, with its own CRM state."""
        return Harness(
            registry=self.registry,
            clock=self.clock,
            time=self.time,
            session=new_session(session_id),
        )


def new_session(session_id: str = "sess_test") -> SessionState:
    return SessionState(session_id=session_id, created_at=NOW, updated_at=NOW)


def make_settings(**overrides: Any) -> ToolsSettings:
    """Settings with no simulated latency or backoff, immune to the developer's .env."""
    values: dict[str, Any] = {"latency_ms": 0, "latency_jitter": 0.0, "retry_backoff_ms": 0}
    return ToolsSettings(_env_file=None, **(values | overrides))


def make_harness(clock: FakeClock | None = None, **settings: Any) -> Harness:
    clock = clock or FakeClock()
    fake_time = FakeTime()
    registry = CrmToolRegistry(
        lambda: MockCrm(clock, rng=random.Random(7)),
        make_settings(**settings),
        sleep=fake_time.sleep,
        rng=random.Random(11),
        timer=fake_time.timer,
    )
    harness = Harness(registry=registry, clock=clock, time=fake_time, session=new_session())
    # Seed this conversation now, so tests that move the clock see the data age.
    registry.crm_for(harness.session.session_id)
    return harness
