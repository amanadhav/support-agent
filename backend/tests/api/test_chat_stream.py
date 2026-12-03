from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
from fastapi import FastAPI

from app.api import create_app
from app.api.sse import sse_events
from app.container import Container
from app.contracts.events import (
    AgentEvent,
    ErrorEvent,
    Heartbeat,
    MessageCompleted,
    MessageDelta,
    SessionEvent,
    TurnCompleted,
)

from .support import POLICY, LiveStream, ScriptedRunner, parse_sse


def delta(text: str = "hi") -> MessageDelta:
    return MessageDelta(turn_id="turn_1", message_id="msg_1", text=text)


def with_runner(container: Container, runner: ScriptedRunner) -> FastAPI:
    container.runner = runner  # type: ignore[assignment]
    return create_app(container)


async def test_stream_framing_ordering_and_headers(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/chat/stream", json={"message": POLICY})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    events = parse_sse(response.text)
    assert isinstance(events[0], SessionEvent)
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].status == "completed"
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert any(isinstance(event, MessageDelta) for event in events)
    assert sum(isinstance(event, MessageCompleted) for event in events) == 1


async def test_second_turn_continues_the_same_session(client: httpx.AsyncClient) -> None:
    first = parse_sse((await client.post("/api/chat/stream", json={"message": POLICY})).text)
    session_id = first[0].session_id

    second_response = await client.post(
        "/api/chat/stream", json={"session_id": session_id, "message": "thanks"}
    )
    second = parse_sse(second_response.text)

    assert second[0].session_id == session_id
    assert second[1].turn_id != first[1].turn_id
    snapshot = (await client.get(f"/api/sessions/{session_id}")).json()
    assert snapshot["turn_count"] == 2


async def test_heartbeat_is_injected_on_an_idle_source() -> None:
    runner = ScriptedRunner([delta()], then="idle")
    frames = sse_events(runner.run_turn(None), heartbeat_seconds=0.02)  # type: ignore[arg-type]

    got = [await anext(frames) for _ in range(3)]
    await frames.aclose()

    events = parse_sse("".join(got))
    assert [event.type for event in events] == ["message.delta", "heartbeat", "heartbeat"]
    assert [event.seq for event in events] == [1, 2, 3]
    heartbeat = events[1]
    assert isinstance(heartbeat, Heartbeat)
    assert heartbeat.turn_id == "turn_1"
    assert runner.closed.is_set()


async def test_no_heartbeat_before_the_first_event() -> None:
    async def source() -> AsyncIterator[AgentEvent]:
        await asyncio.sleep(0.1)
        yield delta()

    frames = sse_events(source(), heartbeat_seconds=0.01)
    first = await anext(frames)
    await frames.aclose()

    assert parse_sse(first)[0].type == "message.delta"


async def test_crash_inside_the_stream_becomes_one_error_event_without_details(
    container: Container,
) -> None:
    app = with_runner(container, ScriptedRunner([delta()], then="fail"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.post("/api/chat/stream", json={"message": "hi"})

    assert response.status_code == 200
    events = parse_sse(response.text)
    assert [event.type for event in events] == ["message.delta", "error"]
    error = events[-1]
    assert isinstance(error, ErrorEvent)
    assert error.code == "INTERNAL"
    assert error.retryable is True
    assert "secret" not in response.text


async def test_client_disconnect_closes_the_runner_promptly(container: Container) -> None:
    runner = ScriptedRunner([delta()], then="idle")
    app = with_runner(container, runner)

    async with LiveStream(app, "/api/chat/stream", {"message": "hi"}) as stream:
        assert stream.status == 200
        assert stream.headers["x-accel-buffering"] == "no"
        first = await stream.next_event()
        assert first is not None and first.type == "message.delta"
        assert not runner.closed.is_set()

        stream.hang_up()
        await stream.finished()

    assert runner.closed.is_set()
    assert runner.cleanup_finished


async def test_interrupt_endpoint_ends_a_running_turn_as_interrupted(
    container: Container,
) -> None:
    app = create_app(container)

    async with LiveStream(app, "/api/chat/stream", {"message": POLICY}) as stream:
        before = await stream.read_until("message.delta")
        delta_event = before[-1]
        assert isinstance(delta_event, MessageDelta)
        session_id = before[0].session_id
        heard = delta_event.text[:5]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as other:
            response = await other.post(
                f"/api/sessions/{session_id}/interrupt", json={"heard_text": heard}
            )
        assert response.json() == {"interrupted": True}

        rest = await stream.read_to_end()
        last = rest[-1]
        assert isinstance(last, TurnCompleted)
        assert last.status == "interrupted"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        snapshot = (await client.get(f"/api/sessions/{session_id}")).json()
    reply = snapshot["transcript"][-1]
    assert reply["role"] == "assistant"
    assert heard in str(reply)
