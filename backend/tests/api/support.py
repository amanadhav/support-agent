"""Helpers for the API tests: strict SSE parsing, scripted runners, and a live stream."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from types import TracebackType
from typing import Any, Self

from starlette.types import ASGIApp, Message

from app.contracts.events import EVENT_ADAPTER, AgentEvent
from app.contracts.interfaces import TurnRequest

POLICY = "Can I get a refund three weeks after being charged?"
TOOL_CHAIN = "I was charged twice this month. My email is bob@startup.example"


def parse_sse(text: str) -> list[AgentEvent]:
    """Parse a complete SSE body, insisting on the exact framing of docs/CONTRACT.md."""
    assert text.endswith("\n\n"), "every SSE message ends with a blank line"
    return [parse_frame(frame) for frame in text.removesuffix("\n\n").split("\n\n")]


def parse_frame(frame: str) -> AgentEvent:
    lines = frame.strip("\n").split("\n")
    assert len(lines) == 2, f"expected an event line and one data line, got {lines!r}"
    assert lines[0].startswith("event: ") and lines[1].startswith("data: ")
    event = EVENT_ADAPTER.validate_json(lines[1].removeprefix("data: "))
    assert lines[0].removeprefix("event: ") == event.type
    return event


class ScriptedRunner:
    """An AgentRunner that yields fixed events, then idles, fails, or ends.

    `closed` is set when its iterator is closed or cancelled, which is how a transport
    tells a runner that the client is gone.
    """

    def __init__(
        self,
        events: Sequence[AgentEvent] = (),
        *,
        then: str = "end",
        error: Exception | None = None,
    ) -> None:
        self.events = list(events)
        self.then = then
        self.error = error or RuntimeError("boom: secret detail")
        self.requests: list[TurnRequest] = []
        self.interrupts: list[dict[str, Any]] = []
        self.closed = asyncio.Event()
        self.cleanup_finished = False

    async def run_turn(self, request: TurnRequest) -> AsyncIterator[AgentEvent]:
        self.requests.append(request)
        try:
            for event in self.events:
                yield event.model_copy(deep=True)
            if self.then == "idle":
                await asyncio.Event().wait()
            if self.then == "fail":
                raise self.error
        finally:
            self.closed.set()
            await asyncio.sleep(0)  # cleanup that needs the event loop, like saving state
            self.cleanup_finished = True

    async def interrupt(
        self, session_id: str, *, turn_id: str | None = None, heard_text: str | None = None
    ) -> bool:
        self.interrupts.append(
            {"session_id": session_id, "turn_id": turn_id, "heard_text": heard_text}
        )
        return True


class LiveStream:
    """One POST against the ASGI app whose response is read event by event.

    httpx's ASGITransport returns a response only after the app has finished it, so it
    can neither observe a stream that is still open nor hang up on one. This client
    reads each chunk as the app sends it, applies backpressure (the app cannot send the
    next chunk before the test has read the previous one), and can disconnect.
    """

    def __init__(self, app: ASGIApp, path: str, payload: dict[str, Any]) -> None:
        self._app = app
        self._path = path
        self._body = json.dumps(payload).encode()
        self._messages: asyncio.Queue[Message] = asyncio.Queue(maxsize=1)
        self._request_sent = False
        self._hung_up = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.status: int | None = None
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> Self:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": self._path,
            "raw_path": self._path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        self._task = asyncio.create_task(self._app(scope, self._receive, self._send))
        start = await self._next_message()
        assert start["type"] == "http.response.start"
        self.status = start["status"]
        self.headers = {key.decode(): value.decode() for key, value in start["headers"]}
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.hang_up()
        await self.finished()

    async def _receive(self) -> Message:
        if not self._request_sent:
            self._request_sent = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._hung_up.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: Message) -> None:
        await self._messages.put(message)

    async def _next_message(self) -> Message:
        async with asyncio.timeout(5):
            return await self._messages.get()

    async def next_event(self) -> AgentEvent | None:
        """The next event of the stream, or None once the app has ended the response."""
        message = await self._next_message()
        assert message["type"] == "http.response.body"
        if not message.get("more_body", False):
            assert message.get("body", b"") == b""
            return None
        return parse_frame(message["body"].decode())

    async def read_until(self, event_type: str) -> list[AgentEvent]:
        """Read up to and including the first event of `event_type`."""
        seen: list[AgentEvent] = []
        while (event := await self.next_event()) is not None:
            seen.append(event)
            if event.type == event_type:
                return seen
        raise AssertionError(f"stream ended before {event_type}")

    async def read_to_end(self) -> list[AgentEvent]:
        events: list[AgentEvent] = []
        while (event := await self.next_event()) is not None:
            events.append(event)
        return events

    def hang_up(self) -> None:
        """Close the connection from the client side."""
        self._hung_up.set()

    async def finished(self) -> None:
        """Wait until the app has finished handling the request."""
        assert self._task is not None
        async with asyncio.timeout(5):
            await self._task
