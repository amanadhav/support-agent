"""Transport-side event stamping.

The agent runner sets `turn_id` on its events. The transport that owns the stream (the SSE
response or the voice WebSocket) stamps `seq` and `ts`, so heartbeats and transport-level
events share one sequence with the runner's events.
"""

from __future__ import annotations

from typing import TypeVar

from app.contracts.events import EventBase

from .clock import epoch_ms

E = TypeVar("E", bound=EventBase)


class EventStamper:
    def __init__(self) -> None:
        self._seq = 0

    def stamp(self, event: E) -> E:
        self._seq += 1
        event.seq = self._seq
        event.ts = epoch_ms()
        return event
