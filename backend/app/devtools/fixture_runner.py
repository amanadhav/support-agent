"""A contract-conformant stand-in for the agent: replays the canonical event fixtures.

It lets the API, the session store, the trace store, and the frontend work end to end
before the real agent exists. Nothing here calls a model. The runner still behaves like a
real one where it matters to its callers: it takes the session lock, keeps the session
and its totals truthful, stores a trace per turn, resets one-shot chaos flags, and
honours interruption through `interrupt()` and through closing the iterator.

Known limit: there is no recorded scenario for confirming or cancelling an action, so
`action_decision` is ignored and a proposed action stays pending.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.contracts.api import DemoAccount
from app.contracts.domain import (
    ChaosFlags,
    Message,
    SessionState,
    Span,
    TextBlock,
    Trace,
)
from app.contracts.events import (
    ActionProposed,
    ActionResult,
    AgentEvent,
    CustomerUpdated,
    EscalationEvent,
    FallbackEvent,
    GuardrailEvent,
    LLMCallEvent,
    MessageCompleted,
    MessageDelta,
    RetrievalEvent,
    SessionEvent,
    StepEvent,
    ToolFinished,
    TraceEvent,
    TurnCompleted,
    VerificationEvent,
)
from app.contracts.interfaces import SessionStore, TraceStore, TurnRequest
from app.core.clock import monotonic_ms, utc_now
from app.core.errors import ConfigurationError
from app.core.ids import new_id
from app.core.settings_base import REPO_ROOT
from app.observability import apply_turn_totals, compute_turn_totals
from app.sessions import interrupt_finished_reply, record_interrupted_reply

from .fixture_script import Fixture, Script

logger = logging.getLogger(__name__)

FIXTURES_DIR = REPO_ROOT / "contracts" / "fixtures"
SCENARIOS = ("policy_answer", "tool_chain", "out_of_scope", "fallback_degraded")

# The customer the tool_chain scenario looks up, offered to the UI as a demo account.
FIXTURE_DEMO_ACCOUNTS = [
    DemoAccount(
        email="bob@startup.example",
        name="Bob Tran",
        tier="pro",
        pin_hint="not asked for by the fixture runner",
        scenario="Pro, charged twice this month: replays the tool chain and a refund proposal",
    )
]

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CHARGED_TWICE = re.compile(r"\bcharged\s+twice\b", re.IGNORECASE)
_POLICY = re.compile(r"\b(?:refund(?:s|ed)?|polic(?:y|ies))\b", re.IGNORECASE)
_UNRELATED = re.compile(
    r"\b(?:weather|forecast|joke|poem|recipe|movie|football|lottery|horoscope)\b", re.IGNORECASE
)


def select_scenario(text: str, chaos: ChaosFlags) -> str:
    """Pick the fixture to replay from the customer's wording and the active chaos flags.

    Checked in this order: a model failure flag wins because it is an explicit request to
    see the degraded path, identity or billing-dispute wording starts the tool chain,
    policy wording gets the grounded answer, clearly unrelated wording is declined, and
    anything else gets the grounded answer too.
    """
    if chaos.llm_timeout or chaos.llm_rate_limit or chaos.llm_server_error or chaos.llm_all_down:
        return "fallback_degraded"
    if _EMAIL.search(text) or _CHARGED_TWICE.search(text):
        return "tool_chain"
    if _POLICY.search(text):
        return "policy_answer"
    if _UNRELATED.search(text):
        return "out_of_scope"
    return "policy_answer"


@dataclass
class _Turn:
    """Bookkeeping for one running turn."""

    request: TurnRequest
    state: SessionState
    turn_id: str
    scenario: str
    script: Script
    started_at: datetime
    started_ms: float
    interrupted: asyncio.Event = field(default_factory=asyncio.Event)
    heard_text: str | None = None
    text: str = ""  # assistant text streamed so far
    first_token_ms: float | None = None
    emitted: list[AgentEvent] = field(default_factory=list)
    finished: bool = False


class FixtureRunner:
    """Implements `AgentRunner` by replaying one recorded scenario per turn."""

    def __init__(
        self,
        *,
        session_store: SessionStore,
        trace_store: TraceStore,
        speed: float = 1.0,
        fixtures_dir: Path = FIXTURES_DIR,
    ) -> None:
        """`speed` scales the recorded pauses: 1.0 is real time, 0 never sleeps."""
        if speed < 0:
            raise ValueError("speed must not be negative")
        self._sessions = session_store
        self._traces = trace_store
        self._speed = speed
        self._fixtures = {name: _load(fixtures_dir / f"{name}.jsonl") for name in SCENARIOS}
        self._active: dict[str, _Turn] = {}  # session id -> the turn holding its lock

    async def run_turn(self, request: TurnRequest) -> AsyncIterator[AgentEvent]:
        state, _ = await self._sessions.get_or_create(request.session_id)
        session_id = state.session_id
        yield SessionEvent(
            session_id=session_id,
            channel=request.channel,
            customer=state.customer,
            resumed=bool(state.transcript),
        )
        async with self._sessions.lock(session_id):
            # An earlier turn may have changed the session while this one waited its turn.
            state = await self._sessions.get(session_id) or state
            turn = self._begin(state, request)
            self._active[session_id] = turn
            try:
                await self._sessions.save(state)  # the user message is visible from here on
                script = turn.script
                for delay_ms, event in zip(script.delays_ms, script.events, strict=True):
                    if await self._pause(turn, delay_ms):
                        break
                    self._apply(turn, event)
                    yield event
                await self._pause(turn, script.reply_delay_ms)
                for event in await self._finish(turn):
                    yield event
            except (GeneratorExit, asyncio.CancelledError):
                # The consumer went away. Closing equals interruption (docs/CONTRACT.md):
                # keep what was streamed, but there is nobody left to send events to.
                if not turn.finished:
                    turn.interrupted.set()
                    await self._finish(turn)
                raise
            finally:
                self._release(turn)

    async def interrupt(
        self, session_id: str, *, turn_id: str | None = None, heard_text: str | None = None
    ) -> bool:
        turn = self._active.get(session_id)
        if turn is None:
            # Voice: the reply finished streaming before the customer finished hearing it.
            if heard_text is None:
                return False
            return await interrupt_finished_reply(
                self._sessions, session_id, heard_text, turn_id=turn_id
            )
        if turn_id is not None and turn_id != turn.turn_id:
            return False
        turn.heard_text = heard_text
        turn.interrupted.set()
        return True

    # ------------------------------------------------------------------ turn phases

    def _begin(self, state: SessionState, request: TurnRequest) -> _Turn:
        """INTAKE: choose the scenario and put the customer's message on the session."""
        chaos = request.chaos if request.chaos is not None else state.chaos
        scenario = select_scenario(request.text, chaos)
        turn_id = new_id("turn")
        script = self._fixtures[scenario].instantiate(session_id=state.session_id, turn_id=turn_id)
        started_at = utc_now()

        script.turn_started.channel = request.channel
        user_message = script.turn_started.user_message
        user_message.text = request.text
        user_message.channel = request.channel
        user_message.created_at = started_at
        script.reply.channel = request.channel
        script.trace.channel = request.channel
        script.trace.user_text = request.text
        script.trace.started_at = started_at

        state.transcript.append(user_message)
        state.history.append(Message(role="user", content=[TextBlock(text=request.text)]))
        logger.info(
            "fixture turn started",
            extra={"session_id": state.session_id, "turn_id": turn_id, "scenario": scenario},
        )
        return _Turn(
            request=request,
            state=state,
            turn_id=turn_id,
            scenario=scenario,
            script=script,
            started_at=started_at,
            started_ms=monotonic_ms(),
        )

    async def _pause(self, turn: _Turn, delay_ms: float) -> bool:
        """Wait out the recorded pause. Returns True as soon as the turn is interrupted."""
        delay = delay_ms / 1000 * self._speed
        if delay > 0 and not turn.interrupted.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(turn.interrupted.wait(), timeout=delay)
        return turn.interrupted.is_set()

    def _apply(self, turn: _Turn, event: AgentEvent) -> None:
        """Mirror an event on the session, the way the real agent's tools would."""
        state = turn.state
        if isinstance(event, MessageDelta):
            turn.text = event.text if event.reset else turn.text + event.text
            if turn.first_token_ms is None:
                turn.first_token_ms = monotonic_ms() - turn.started_ms
        elif isinstance(event, CustomerUpdated):
            state.customer = event.customer
        elif isinstance(event, ActionProposed):
            action, now = event.action, utc_now()
            if action.expires_at is not None:
                action.expires_at = now + (action.expires_at - action.created_at)
            action.created_at = now
            action.proposed_turn = state.turn_count + 1
            state.pending_action = action
        elif isinstance(event, ActionResult):
            pending = state.pending_action
            if pending is not None and pending.action_id == event.action_id:
                state.pending_action = None
        elif isinstance(event, EscalationEvent):
            event.ticket.created_at = utc_now()
            state.tickets.append(event.ticket)
        turn.emitted.append(event)

    async def _finish(self, turn: _Turn) -> list[AgentEvent]:
        """FINALIZE: persist the reply, the trace, and the session. Returns the closing events."""
        turn.finished = True
        state, script, now = turn.state, turn.script, utc_now()
        closing: list[StepEvent] = []
        if turn.interrupted.is_set():
            closing = _close_open_steps(turn)
            partial = script.reply.model_copy(update={"text": turn.text, "created_at": now})
            reply = record_interrupted_reply(state, partial, heard_text=turn.heard_text)
            trace = _interrupted_trace(turn, closing, reply.text, now)
        else:
            reply = script.reply.model_copy(update={"created_at": now})
            state.transcript.append(reply)
            state.history.append(Message(role="assistant", content=[TextBlock(text=reply.text)]))
            trace = script.trace.model_copy(update={"ended_at": now})

        state.turn_count += 1
        state.totals = apply_turn_totals(state.totals, trace.totals)
        if not state.chaos.sticky:
            state.chaos = ChaosFlags()
        await self._traces.add(trace)
        await self._sessions.save(state)
        self._release(turn)  # from here on there is nothing left to interrupt
        logger.info(
            "fixture turn finished",
            extra={"session_id": state.session_id, "turn_id": turn.turn_id, "status": trace.status},
        )
        return [
            *closing,
            MessageCompleted(turn_id=turn.turn_id, message=reply),
            TraceEvent(turn_id=turn.turn_id, trace=trace),
            TurnCompleted(turn_id=turn.turn_id, status=trace.status, totals=trace.totals),
        ]

    def _release(self, turn: _Turn) -> None:
        if self._active.get(turn.state.session_id) is turn:
            del self._active[turn.state.session_id]


def _load(path: Path) -> Fixture:
    try:
        return Fixture.load(path)
    except FileNotFoundError as error:
        raise ConfigurationError(
            f"The fixture runner needs {path}. Regenerate the fixtures with "
            "'uv run python -m scripts.export_contracts' from backend/."
        ) from error


def _close_open_steps(turn: _Turn) -> list[StepEvent]:
    """Events that end every step still running, so no step is left spinning."""
    last_status: dict[str, StepEvent] = {}
    for event in turn.emitted:
        if isinstance(event, StepEvent):
            last_status[event.step_id] = event
    return [
        event.model_copy(update={"status": "skipped", "detail": "interrupted"})
        for event in last_status.values()
        if event.status == "running"
    ]


def _interrupted_trace(
    turn: _Turn, closing: Sequence[StepEvent], reply_text: str, ended_at: datetime
) -> Trace:
    """The recorded trace cut down to what happened before the interruption."""
    recorded, emitted = turn.script.trace, turn.emitted
    recorded_spans = {span.span_id: span for span in recorded.spans}
    ended_steps = [e for e in emitted if isinstance(e, StepEvent) and e.status != "running"]

    def span_for(step: StepEvent) -> Span:
        span_id = f"span_{step.step_id}"
        recorded_span = recorded_spans.get(span_id)
        return Span(
            span_id=span_id,
            kind=step.kind,
            label=step.label,
            status=step.status,
            start_ms=recorded_span.start_ms if recorded_span is not None else 0.0,
            latency_ms=step.latency_ms,
            detail=step.detail,
        )

    llm_calls = [e.record for e in emitted if isinstance(e, LLMCallEvent)]
    tool_calls = [e.record for e in emitted if isinstance(e, ToolFinished)]
    kinds = {type(e) for e in emitted}
    return recorded.model_copy(
        update={
            "status": "interrupted",
            "ended_at": ended_at,
            "assistant_text": reply_text,
            "intent": recorded.intent if any(s.step_id == "intent" for s in ended_steps) else None,
            "spans": [span_for(step) for step in (*ended_steps, *closing)],
            "llm_calls": llm_calls,
            "tool_calls": tool_calls,
            "retrieval": recorded.retrieval if RetrievalEvent in kinds else None,
            "verification": recorded.verification if VerificationEvent in kinds else None,
            "guardrails": [e.record for e in emitted if isinstance(e, GuardrailEvent)],
            "fallbacks": [e.record for e in emitted if isinstance(e, FallbackEvent)],
            "prompt": recorded.prompt if turn.text else None,
            "totals": compute_turn_totals(
                llm_calls,
                tool_calls,
                latency_ms=monotonic_ms() - turn.started_ms,
                ttft_ms=turn.first_token_ms,
            ),
        }
    )
