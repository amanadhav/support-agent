from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.contracts.events import EVENT_ADAPTER, AgentEvent
from app.contracts.interfaces import TurnRequest
from app.devtools import FixtureRunner
from app.devtools.fixture_runner import FIXTURES_DIR
from app.observability import InMemoryTraceStore
from app.sessions import InMemorySessionStore

# One message per scenario, taken from the wording rules of the runner.
POLICY = "Can I get a refund three weeks after being charged?"
TOOL_CHAIN = "I was charged twice this month. My email is bob@startup.example"
OUT_OF_SCOPE = "What is the weather in Phoenix today?"


@pytest.fixture
def sessions() -> InMemorySessionStore:
    return InMemorySessionStore(ttl_seconds=3600)


@pytest.fixture
def traces() -> InMemoryTraceStore:
    return InMemoryTraceStore()


@pytest.fixture
def runner(sessions: InMemorySessionStore, traces: InMemoryTraceStore) -> FixtureRunner:
    return FixtureRunner(session_store=sessions, trace_store=traces, speed=0)


def turn(text: str, session_id: str | None = None, **fields: object) -> TurnRequest:
    return TurnRequest(session_id=session_id, text=text, **fields)


async def collect(stream: AsyncIterator[AgentEvent]) -> list[AgentEvent]:
    return [event async for event in stream]


def recorded(scenario: str) -> list[AgentEvent]:
    """The canonical fixture stream, as committed."""
    lines = (FIXTURES_DIR / f"{scenario}.jsonl").read_text(encoding="utf-8").splitlines()
    return [EVENT_ADAPTER.validate_json(line) for line in lines]


def as_json(events: list[AgentEvent]) -> str:
    return json.dumps([event.model_dump(mode="json") for event in events])


def copy_fixtures(target: Path) -> Path:
    """Copy the canonical fixtures so a test can replace one of them."""
    for source in FIXTURES_DIR.glob("*.jsonl"):
        (target / source.name).write_bytes(source.read_bytes())
    return target
