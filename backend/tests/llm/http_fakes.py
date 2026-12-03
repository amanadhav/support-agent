"""Offline HTTP layer for adapter tests.

The real SDK clients run against an in-memory transport that replays recorded-style
responses, so the tests cover the SDK's own parsing and error classes, not a guess at them.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

import httpx2

Reply = httpx2.Response | Exception | Callable[[httpx2.Request], httpx2.Response]


class ReplayTransport(httpx2.AsyncBaseTransport):
    """Answers each request with the next queued reply and records what was sent."""

    def __init__(self, replies: Iterable[Reply]) -> None:
        self._replies = deque(replies)
        self.requests: list[httpx2.Request] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self._replies:
            raise AssertionError(f"unexpected extra request to {request.url}")
        reply = self._replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx2.Response):
            return reply
        return reply(request)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]

    @property
    def body(self) -> dict[str, Any]:
        assert len(self.requests) == 1, f"expected one request, saw {len(self.requests)}"
        return self.bodies[0]


class DroppedStream(httpx2.AsyncByteStream):
    """A response body that delivers some bytes and then loses the connection."""

    def __init__(self, head: bytes) -> None:
        self._head = head

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._head
        raise httpx2.ReadError("connection reset by peer")


def sse_response(body: bytes) -> httpx2.Response:
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def dropped_sse_response(head: bytes) -> httpx2.Response:
    return httpx2.Response(
        200, headers={"content-type": "text/event-stream"}, stream=DroppedStream(head)
    )


def json_response(
    status: int, body: dict[str, Any], headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(status, json=body, headers=headers)


def named_events(events: Iterable[dict[str, Any]]) -> bytes:
    """Anthropic style SSE: every event carries its type as the event name."""
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    ).encode()


def data_events(chunks: Iterable[dict[str, Any]], *, done: bool = True) -> bytes:
    """OpenAI style SSE: bare data lines, closed by the [DONE] sentinel."""
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
    return (body + ("data: [DONE]\n\n" if done else "")).encode()
