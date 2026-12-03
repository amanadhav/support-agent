from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

from app.contracts.domain import ChaosFlags, DisplayMessage, Message, TextBlock
from app.contracts.events import (
    EVENT_ADAPTER,
    AgentEvent,
    MessageCompleted,
    MessageDelta,
    StepEvent,
    TraceEvent,
    TurnCompleted,
)
from app.devtools import FixtureRunner
from app.observability import InMemoryTraceStore
from app.sessions import InMemorySessionStore

from .conftest import POLICY, TOOL_CHAIN, collect, copy_fixtures, recorded, turn


async def read_until(stream: AsyncIterator[AgentEvent], event_type: str) -> list[AgentEvent]:
    """Pull events up to and including the first one of `event_type`."""
    seen: list[AgentEvent] = []
    async for event in stream:
        seen.append(event)
        if event.type == event_type:
            return seen
    raise AssertionError(f"stream ended before {event_type}")


async def transcript_of(sessions: InMemorySessionStore, session_id: str) -> list[DisplayMessage]:
    state = await sessions.get(session_id)
    assert state is not None
    return state.transcript


async def test_interrupt_ends_the_turn_with_the_closing_events(
    runner: FixtureRunner, sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    stream = runner.run_turn(turn(POLICY))
    before = await read_until(stream, "message.delta")
    session_id, turn_id = before[0].session_id, before[1].turn_id
    heard = before[-1].text[:9]

    assert await runner.interrupt(session_id, heard_text=heard) is True
    after = await collect(stream)

    assert [event.type for event in after] == [
        "step",
        "message.completed",
        "trace",
        "turn.completed",
    ]
    closed, completed, trace_event, outcome = after
    assert isinstance(closed, StepEvent)
    assert (closed.step_id, closed.status, closed.detail) == ("reason", "skipped", "interrupted")
    assert isinstance(completed, MessageCompleted)
    assert completed.message.interrupted is True and completed.message.text == heard
    assert completed.message.citations == []
    assert isinstance(outcome, TurnCompleted) and outcome.status == "interrupted"
    assert {event.turn_id for event in after} == {turn_id}
    for event in after:
        assert EVENT_ADAPTER.validate_json(event.model_dump_json()) == event

    assert isinstance(trace_event, TraceEvent)
    trace = trace_event.trace
    assert trace.status == "interrupted" and trace.assistant_text == heard
    assert outcome.totals == trace.totals
    assert await traces.get(turn_id) == trace

    state = await sessions.get(session_id)
    assert state is not None
    assert [(m.role, m.text, m.interrupted) for m in state.transcript] == [
        ("user", POLICY, False),
        ("assistant", heard, True),
    ]
    assert state.history[-1] == Message(role="assistant", content=[TextBlock(text=heard)])
    assert state.turn_count == 1 and state.totals.turns == 1


async def test_interrupted_trace_reports_only_what_happened(runner: FixtureRunner) -> None:
    stream = runner.run_turn(turn(POLICY))
    before = await read_until(stream, "message.delta")

    await runner.interrupt(before[0].session_id)
    trace = (await collect(stream))[-2].trace

    assert {span.span_id: span.status for span in trace.spans} == {
        "span_intent": "done",
        "span_retrieve": "done",
        "span_gate": "done",
        "span_reason": "skipped",
    }
    assert [call.purpose for call in trace.llm_calls] == ["intent"]
    assert trace.totals.llm_calls == 1 and trace.totals.input_tokens == 412
    assert trace.totals.ttft_ms is not None and trace.totals.ttft_ms <= trace.totals.latency_ms
    assert trace.intent == "policy_question"
    assert trace.retrieval is not None and trace.prompt is not None
    assert trace.verification is None  # the verification step never ran


async def test_interrupt_before_any_text_stores_an_empty_interrupted_reply(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    stream = runner.run_turn(turn(TOOL_CHAIN))
    before = await read_until(stream, "tool.started")

    await runner.interrupt(before[0].session_id)
    after = await collect(stream)

    closed = [event.step_id for event in after if isinstance(event, StepEvent)]
    assert closed[0] == "reason" and closed[1].startswith("tool:") and len(closed) == 2
    trace = after[-2].trace
    assert after[-3].message.text == "" and after[-3].message.interrupted is True
    assert trace.tool_calls == [] and trace.prompt is None and trace.totals.ttft_ms is None
    state = await sessions.get(before[0].session_id)
    assert state is not None
    assert state.history == [Message(role="user", content=[TextBlock(text=TOOL_CHAIN)])]
    assert state.transcript[-1].interrupted is True


async def test_interrupt_without_heard_text_keeps_everything_streamed(
    runner: FixtureRunner,
) -> None:
    stream = runner.run_turn(turn(POLICY))
    before = await read_until(stream, "message.delta")
    before += [await anext(stream), await anext(stream)]
    streamed = "".join(event.text for event in before if isinstance(event, MessageDelta))

    await runner.interrupt(before[0].session_id)
    after = await collect(stream)

    assert after[-3].message.text == streamed
    assert len(streamed) > 0 and streamed != recorded("policy_answer")[-3].message.text


async def test_interrupt_reports_whether_a_turn_was_running(runner: FixtureRunner) -> None:
    assert await runner.interrupt("sess_unknown") is False

    stream = runner.run_turn(turn(POLICY))
    before = await read_until(stream, "turn.started")
    session_id, turn_id = before[0].session_id, before[1].turn_id

    assert await runner.interrupt(session_id, turn_id="turn_other") is False
    assert await runner.interrupt(session_id, turn_id=turn_id) is True
    await collect(stream)
    assert await runner.interrupt(session_id) is False


async def test_interrupt_after_the_reply_was_stored_changes_nothing(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    stream = runner.run_turn(turn(POLICY))
    before = await read_until(stream, "message.completed")

    assert await runner.interrupt(before[0].session_id) is False
    after = await collect(stream)

    assert after[-1].status == "completed"
    state = await sessions.get(before[0].session_id)
    assert state is not None and state.transcript[-1].interrupted is False


async def test_closing_the_iterator_stores_the_partial_reply_as_interrupted(
    runner: FixtureRunner, sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    stream = runner.run_turn(turn(POLICY))
    before = await read_until(stream, "message.delta")
    session_id, turn_id = before[0].session_id, before[1].turn_id

    await stream.aclose()

    state = await sessions.get(session_id)
    assert state is not None
    reply = state.transcript[-1]
    assert (reply.role, reply.interrupted, reply.text) == ("assistant", True, before[-1].text)
    assert state.history[-1] == Message(role="assistant", content=[TextBlock(text=reply.text)])
    assert state.turn_count == 1
    trace = await traces.get(turn_id)
    assert trace is not None and trace.status == "interrupted"
    assert await runner.interrupt(session_id) is False


async def test_session_is_usable_again_after_the_iterator_was_closed(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    stream = runner.run_turn(turn(POLICY))
    session_id = (await read_until(stream, "message.delta"))[0].session_id
    await stream.aclose()

    async with asyncio.timeout(2):
        events = await collect(runner.run_turn(turn(POLICY, session_id=session_id)))

    assert events[-1].status == "completed"
    state = await sessions.get(session_id)
    assert state is not None
    assert [m.interrupted for m in state.transcript] == [False, True, False, False]
    assert [m.role for m in state.history] == ["user", "assistant", "user", "assistant"]


async def test_closing_after_the_reply_was_stored_keeps_the_turn_completed(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    stream = runner.run_turn(turn(POLICY))
    session_id = (await read_until(stream, "message.completed"))[0].session_id

    await stream.aclose()

    state = await sessions.get(session_id)
    assert state is not None
    assert state.turn_count == 1 and len(state.transcript) == 2
    assert state.transcript[-1].interrupted is False


async def test_cancelling_the_consumer_during_a_pause_counts_as_interruption(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    runner = FixtureRunner(session_store=sessions, trace_store=traces, speed=100)
    stream = runner.run_turn(turn(POLICY))
    session_id = (await anext(stream)).session_id
    # The next event is turn.started, which the runner holds back for a 2 s pause here.
    consumer = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.05)
    assert [m.role for m in await transcript_of(sessions, session_id)] == ["user"]

    consumer.cancel()
    await asyncio.gather(consumer, return_exceptions=True)

    assert consumer.cancelled()
    assert [(m.role, m.interrupted) for m in await transcript_of(sessions, session_id)] == [
        ("user", False),
        ("assistant", True),
    ]
    assert await runner.interrupt(session_id) is False


async def test_interrupt_wakes_a_turn_that_is_waiting_out_a_pause(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    runner = FixtureRunner(session_store=sessions, trace_store=traces, speed=10)
    # The degraded recording waits 8 s for the model: 80 s at this speed.
    stream = runner.run_turn(turn(POLICY, chaos=ChaosFlags(llm_timeout=True)))
    session_id = (await read_until(stream, "step"))[0].session_id
    rest = asyncio.create_task(collect(stream))
    await asyncio.sleep(0.05)  # let the turn settle into the long pause

    assert await runner.interrupt(session_id) is True
    async with asyncio.timeout(2):
        after = await rest

    assert [event.type for event in after] == [
        "step",
        "message.completed",
        "trace",
        "turn.completed",
    ]
    assert after[-1].status == "interrupted"


async def test_one_shot_chaos_flags_are_cleared_by_an_interrupted_turn(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    state = await sessions.create()
    state.chaos = ChaosFlags(tool_failure="once")
    await sessions.save(state)
    stream = runner.run_turn(turn(POLICY, session_id=state.session_id))
    await read_until(stream, "turn.started")

    await stream.aclose()

    stored = await sessions.get(state.session_id)
    assert stored is not None and stored.chaos == ChaosFlags()


async def test_interrupted_text_restarts_at_a_reset_delta(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore, tmp_path: Path
) -> None:
    canonical = recorded("out_of_scope")
    draft = next(event for event in canonical if isinstance(event, MessageDelta))
    regenerated = draft.model_copy(update={"text": "Second attempt.", "reset": True})
    position = canonical.index(draft) + 1
    stream_with_reset = [*canonical[:position], regenerated, *canonical[position:]]
    fixtures_dir = copy_fixtures(tmp_path)
    (fixtures_dir / "out_of_scope.jsonl").write_text(
        "\n".join(event.model_dump_json() for event in stream_with_reset), encoding="utf-8"
    )
    runner = FixtureRunner(
        session_store=sessions, trace_store=traces, speed=0, fixtures_dir=fixtures_dir
    )
    stream = runner.run_turn(turn("What is the weather today?"))
    before = await read_until(stream, "message.delta")
    before.append(await anext(stream))

    await runner.interrupt(before[0].session_id)
    after = await collect(stream)

    assert after[-3].message.text == "Second attempt."
