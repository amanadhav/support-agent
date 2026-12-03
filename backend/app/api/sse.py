"""Server-sent events transport for the chat stream (docs/CONTRACT.md, "SSE framing").

Two pieces:

* `sse_events` turns a runner's event iterator into SSE frames. It owns the stream, so it
  stamps `seq` and `ts`, adds heartbeats, and turns a crash into one `error` event.
* `EventStreamResponse` sends those frames and watches for the client hanging up, at
  which point the runner is closed right away. Closing equals interruption.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass

from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.contracts.events import AgentEvent, ErrorEvent, Heartbeat
from app.core.errors import ApiError, InternalError
from app.core.events import EventStamper

logger = logging.getLogger(__name__)

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def format_sse(event: AgentEvent) -> str:
    """One SSE message: the event type, then the event as JSON on a single line."""
    return f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"


@dataclass(frozen=True)
class _EndOfStream:
    error: Exception | None = None


async def sse_events(
    source: AsyncIterator[AgentEvent], heartbeat_seconds: float
) -> AsyncGenerator[str, None]:
    """Frame `source` as SSE messages until it ends, fails, or the consumer leaves.

    The runner is iterated by one dedicated task for the whole stream. That keeps
    task-bound constructs inside the runner (timeouts, task groups) valid across its
    yields, and lets this generator wait for "next event or heartbeat" without ever
    cancelling a half-finished step of the runner. The hand-over queue holds a single
    event, so the runner never gets far ahead of what the client has been sent.

    A heartbeat is sent whenever `heartbeat_seconds` pass without an event, once the
    stream has begun: the runner's first event stays first. It carries the id of the turn
    in progress, or none before a turn has started.

    When this generator is closed or cancelled, the runner task is cancelled and the
    runner's iterator closed before control returns, so its cleanup has already run.
    """
    stamper = EventStamper()
    queue: asyncio.Queue[AgentEvent | _EndOfStream] = asyncio.Queue(maxsize=1)
    pump = asyncio.create_task(_pump(source, queue), name="sse-pump")
    turn_id: str | None = None
    begun = False
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                if begun:
                    yield format_sse(stamper.stamp(Heartbeat(turn_id=turn_id)))
                continue
            if isinstance(item, _EndOfStream):
                if item.error is not None:
                    yield format_sse(stamper.stamp(_error_event(item.error, turn_id)))
                return
            begun = True
            turn_id = item.turn_id or turn_id
            yield format_sse(stamper.stamp(item))
    finally:
        await _stop(pump)


async def _pump(
    source: AsyncIterator[AgentEvent], queue: asyncio.Queue[AgentEvent | _EndOfStream]
) -> None:
    end = _EndOfStream()
    try:
        async for event in source:
            await queue.put(event)
    except Exception as error:  # reported to the client as an error event, never raised
        end = _EndOfStream(error)
    finally:
        # Reached with the runner suspended at a yield when this task is cancelled while
        # handing over an event: closing it is what tells the runner the consumer left.
        aclose = getattr(source, "aclose", None)
        if aclose is not None:
            await aclose()
    await queue.put(end)


async def _stop(pump: asyncio.Task[None]) -> None:
    """Cancel the pump and wait for the runner's cleanup to finish."""
    pump.cancel()
    try:
        await pump
    except asyncio.CancelledError:
        # Expected from the pump. When this task is itself being cancelled, pass it on.
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
    except Exception:
        logger.exception("runner cleanup failed after the event stream closed")


def _error_event(error: Exception, turn_id: str | None) -> ErrorEvent:
    if isinstance(error, ApiError) and error.status_code < 500:
        return ErrorEvent(turn_id=turn_id, code=error.code, message=error.message)
    logger.error("event stream failed", exc_info=error)
    internal = InternalError()
    return ErrorEvent(turn_id=turn_id, code=internal.code, message=internal.message, retryable=True)


class EventStreamResponse(StreamingResponse):
    """A `text/event-stream` response that notices a disconnect while the stream is idle.

    A plain streaming response only learns that the client is gone when it next writes,
    which for an idle stream means the next heartbeat. This one listens for the ASGI
    disconnect message alongside writing, and cancels the writer the moment it arrives.
    """

    media_type = "text/event-stream"

    def __init__(self, frames: AsyncGenerator[str, None]) -> None:
        super().__init__(frames, headers=SSE_HEADERS)
        self._frames = frames

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        writer = asyncio.create_task(self._write(send), name="sse-writer")
        watcher = asyncio.create_task(_until_disconnect(receive), name="sse-disconnect")
        try:
            await asyncio.wait({writer, watcher}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            watcher.cancel()
            writer.cancel()  # no effect when it already finished
            outcome, _ = await asyncio.gather(writer, watcher, return_exceptions=True)
        # A failed write to a client that is gone is a disconnect, not an error.
        if isinstance(outcome, Exception) and not isinstance(outcome, OSError):
            raise outcome

    async def _write(self, send: Send) -> None:
        async with aclosing(self._frames):
            await send(
                {
                    "type": "http.response.start",
                    "status": self.status_code,
                    "headers": self.raw_headers,
                }
            )
            async for frame in self._frames:
                body = frame.encode(self.charset)
                await send({"type": "http.response.body", "body": body, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _until_disconnect(receive: Receive) -> None:
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return
