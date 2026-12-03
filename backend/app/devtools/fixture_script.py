"""Turn a recorded event fixture into a script for one real turn.

A fixture (contracts/fixtures/<scenario>.jsonl) is one canonical stream with fixed ids.
`Fixture.instantiate` returns the same turn with fresh ids, so every replay is a distinct
turn of a distinct session, plus the recorded pause before each event.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from app.contracts.domain import DisplayMessage, Trace
from app.contracts.events import (
    EVENT_ADAPTER,
    ActionProposed,
    ActionResult,
    AgentEvent,
    LLMCallEvent,
    MessageCompleted,
    MessageDelta,
    SessionEvent,
    ToolFinished,
    ToolProgress,
    ToolStarted,
    TraceEvent,
    TurnCompleted,
    TurnStarted,
)
from app.core.ids import new_id

_ID_CHARS = "A-Za-z0-9_"


@dataclass
class Script:
    """One turn, ready to replay.

    `events` runs from `turn.started` to the last event before `message.completed`, and
    `delays_ms[i]` is the recorded pause before `events[i]`. The reply and the trace are
    kept apart because the runner rebuilds them when a turn is interrupted, and derives
    the closing `turn.completed` from the trace. The stream's first event, `session`, is
    not part of the script: the runner builds it from the real session.
    """

    turn_started: TurnStarted  # also events[0]
    events: list[AgentEvent]
    delays_ms: list[float]
    reply: DisplayMessage
    reply_delay_ms: float
    trace: Trace


class Fixture:
    def __init__(self, name: str, lines: Sequence[str]) -> None:
        self.name = name
        raw = [json.loads(line) for line in lines if line.strip()]
        recorded = [EVENT_ADAPTER.validate_python(item) for item in raw]
        session, turn_started = _split(name, recorded)[:2]

        self._raw = [{**item, "seq": 0, "ts": 0.0} for item in raw]  # the transport stamps
        self._delays_ms = [max(0.0, after.ts - before.ts) for before, after in pairwise(recorded)]
        self._session_id = session.session_id
        self._turn_id = turn_started.user_message.turn_id
        self._id_prefixes = _recorded_ids(recorded)
        recorded_ids = [self._session_id, self._turn_id, *self._id_prefixes]
        # Longest first so an id that contains another (a message id built from the turn
        # id) is matched as a whole. The guards keep call_1 from matching inside call_10.
        alternatives = "|".join(re.escape(i) for i in sorted(recorded_ids, key=len, reverse=True))
        self._id_pattern = re.compile(rf"(?<![{_ID_CHARS}])(?:{alternatives})(?![{_ID_CHARS}])")

    @classmethod
    def load(cls, path: Path) -> Fixture:
        return cls(path.stem, path.read_text(encoding="utf-8").splitlines())

    def instantiate(self, *, session_id: str, turn_id: str) -> Script:
        """Return the recorded turn under new ids.

        Every recorded id is replaced consistently wherever it occurs, including inside
        derived ids such as the step id `tool:<call_id>`.
        """
        fresh = {self._session_id: session_id, self._turn_id: turn_id}
        fresh.update({old: new_id(prefix) for old, prefix in self._id_prefixes.items()})

        def swap_ids(text: str) -> str:
            return self._id_pattern.sub(lambda match: fresh[match.group(0)], text)

        events = [EVENT_ADAPTER.validate_python(_map_strings(item, swap_ids)) for item in self._raw]
        _, turn_started, body, completed, trace_event, _ = _split(self.name, events)
        return Script(
            turn_started=turn_started,
            events=[turn_started, *body],
            delays_ms=self._delays_ms[: len(body) + 1],
            reply=completed.message,
            reply_delay_ms=self._delays_ms[len(body) + 1],
            trace=trace_event.trace,
        )


def _split(
    name: str, events: Sequence[AgentEvent]
) -> tuple[
    SessionEvent, TurnStarted, list[AgentEvent], MessageCompleted, TraceEvent, TurnCompleted
]:
    """Take a stream apart, or fail when it does not have the shape the runner replays."""
    match events:
        case [
            SessionEvent() as session,
            TurnStarted() as turn_started,
            *body,
            MessageCompleted() as completed,
            TraceEvent() as trace_event,
            TurnCompleted() as outcome,
        ] if not any(isinstance(event, MessageCompleted) for event in body):
            return session, turn_started, body, completed, trace_event, outcome
    raise ValueError(
        f"fixture {name!r} must be: session, turn.started, any events, one "
        "message.completed, trace, turn.completed"
    )


def _recorded_ids(recorded: Sequence[AgentEvent]) -> dict[str, str]:
    """Map every message, call, and action id in the fixture to its id prefix."""
    ids: dict[str, str] = {}
    for event in recorded:
        if isinstance(event, TurnStarted):
            ids[event.user_message.id] = "msg"
        elif isinstance(event, MessageDelta):
            ids[event.message_id] = "msg"
        elif isinstance(event, MessageCompleted):
            ids[event.message.id] = "msg"
        elif isinstance(event, ToolStarted | ToolProgress):
            ids[event.call_id] = "call"
        elif isinstance(event, ToolFinished | LLMCallEvent):
            ids[event.record.call_id] = "call"
        elif isinstance(event, ActionProposed):
            ids[event.action.action_id] = "act"
        elif isinstance(event, ActionResult):
            ids[event.action_id] = "act"
    return ids


def _map_strings(value: Any, transform: Callable[[str], str]) -> Any:
    """Apply `transform` to every string value of a JSON-like structure. Keys are kept."""
    if isinstance(value, dict):
        return {key: _map_strings(item, transform) for key, item in value.items()}
    if isinstance(value, list):
        return [_map_strings(item, transform) for item in value]
    if isinstance(value, str):
        return transform(value)
    return value
