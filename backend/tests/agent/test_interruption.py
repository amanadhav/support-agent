from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.contracts.domain import TextBlock, ToolUseBlock
from app.contracts.events import AgentEvent, MessageCompleted, StepEvent
from app.contracts.interfaces import ToolContext, ToolResult, TurnRequest
from app.contracts.llm import TextDelta
from app.sessions.history import LATE_INTERRUPTION_MARKER

from .conftest import (
    FakeRegistry,
    Hang,
    Harness,
    ScriptedGateway,
    answer,
    assert_contract,
    assert_history_valid,
    intent,
    of_type,
    tool_calls,
)

MakeHarness = Callable[..., Harness]


async def read_until(stream: AsyncIterator[AgentEvent], event_type: str) -> list[AgentEvent]:
    seen: list[AgentEvent] = []
    async for event in stream:
        seen.append(event)
        if event.type == event_type:
            return seen
    raise AssertionError(f"stream ended before {event_type}")


def hanging_answer(first: str) -> list[Any]:
    return [TextDelta(text=first), Hang()]


def other_tasks() -> set[asyncio.Task[Any]]:
    return {task for task in asyncio.all_tasks() if task is not asyncio.current_task()}


async def test_closing_the_iterator_stores_the_partial_reply(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway(
        [hanging_answer("Refunds are available ")], intent=[intent("policy_question")]
    )
    harness = make_harness(gateway)
    stream = harness.runner.run_turn(TurnRequest(text="Can I get a refund?"))

    seen = await read_until(stream, "message.delta")
    await stream.aclose()  # type: ignore[attr-defined]

    session_id, turn_id = seen[0].session_id, seen[1].turn_id
    state = await harness.session(session_id)
    reply = state.transcript[-1]
    assert (reply.role, reply.text, reply.interrupted) == (
        "assistant",
        "Refunds are available ",
        True,
    )
    assert state.history[-1].content == [TextBlock(text="Refunds are available ")]
    assert state.turn_count == 1
    trace = await harness.traces.get(turn_id)
    assert trace is not None and trace.status == "interrupted"
    assert all(span.status != "running" for span in trace.spans)
    assert gateway.open_streams == 0
    assert other_tasks() == set()
    assert await harness.runner.interrupt(session_id) is False


async def test_interrupt_with_heard_text_finishes_the_stream(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway(
        [hanging_answer("Refunds are available within 30 days.")],
        intent=[intent("policy_question")],
    )
    harness = make_harness(gateway)
    stream = harness.runner.run_turn(TurnRequest(text="Can I get a refund?"))
    before = await read_until(stream, "message.delta")
    session_id = before[0].session_id

    assert await harness.runner.interrupt(session_id, turn_id="turn_other") is False
    assert await harness.runner.interrupt(session_id, heard_text="Refunds are") is True
    after = [event async for event in stream]

    events = before + after
    completed = assert_contract(events)
    assert [e.type for e in after] == ["step", "message.completed", "trace", "turn.completed"]
    closed = after[0]
    assert isinstance(closed, StepEvent)
    assert (closed.step_id, closed.status, closed.detail) == ("reason", "skipped", "interrupted")
    assert completed.message.text == "Refunds are" and completed.message.interrupted
    assert events[-1].status == "interrupted"
    state = await harness.session(session_id)
    assert state.transcript[-1].text == "Refunds are"
    assert state.history[-1].content == [TextBlock(text="Refunds are")]
    assert gateway.open_streams == 0
    assert other_tasks() == set()


async def test_interrupt_during_a_tool_drops_the_dangling_call(make_harness: MakeHarness) -> None:
    started = asyncio.Event()

    async def slow_lookup(tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("never finishes")

    gateway = ScriptedGateway(
        [tool_calls(("call_s", "get_subscription", {}), text="Checking your plan.")],
        intent=[intent("account_info")],
    )
    harness = make_harness(gateway, tools=FakeRegistry({"get_subscription": slow_lookup}))
    stream = harness.runner.run_turn(TurnRequest(text="What plan am I on?"))
    before = await read_until(stream, "tool.started")
    await started.wait()

    assert await harness.runner.interrupt(before[0].session_id) is True
    events = before + [event async for event in stream]

    completed = assert_contract(events)
    assert completed.message.text == "Checking your plan."
    closed = {e.step_id: e.status for e in of_type(events, StepEvent)}
    assert closed["tool:call_s"] == "skipped" and closed["reason"] == "skipped"
    state = await harness.session(before[0].session_id)
    assert_history_valid(state.history)
    assert not any(
        isinstance(block, ToolUseBlock) for message in state.history for block in message.content
    )
    assert state.history[-1].content == [TextBlock(text="Checking your plan.")]
    assert other_tasks() == set()


async def test_interrupt_before_any_text_stores_an_empty_reply(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway([[Hang()]], intent=[intent("chitchat")])
    harness = make_harness(gateway)
    stream = harness.runner.run_turn(TurnRequest(text="hello"))
    before = await read_until(stream, "step")
    while True:  # wait until the model call is in flight
        if gateway.requests:
            break
        await asyncio.sleep(0)

    await harness.runner.interrupt(before[0].session_id)
    events = before + [event async for event in stream]

    completed = assert_contract(events)
    assert isinstance(completed, MessageCompleted)
    assert completed.message.text == "" and completed.message.interrupted
    state = await harness.session(before[0].session_id)
    assert state.history[-1].role == "user"  # no empty assistant message in history


async def test_late_interrupt_truncates_a_finished_voice_reply(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway(
        [
            answer("Hello there, I can help with refunds and billing questions today."),
            answer("Sure."),
        ],
        intent=[intent("chitchat"), intent("chitchat")],
    )
    harness = make_harness(gateway)
    events = [e async for e in harness.runner.run_turn(TurnRequest(text="hi", channel="voice"))]
    completed = assert_contract(events)
    session_id, turn_id = events[0].session_id, completed.turn_id

    assert await harness.runner.interrupt(session_id, turn_id=turn_id) is False  # no heard_text
    assert (
        await harness.runner.interrupt(session_id, turn_id="turn_other", heard_text="Hello")
        is False
    )
    assert await harness.runner.interrupt(session_id, heard_text="Your refund is approved") is False
    assert (
        await harness.runner.interrupt(session_id, turn_id=turn_id, heard_text="Hello there")
        is True
    )

    state = await harness.session(session_id)
    reply = state.transcript[-1]
    assert (reply.text, reply.interrupted) == ("Hello there", True)
    assert state.history[-1].content == [TextBlock(text=f"Hello there {LATE_INTERRUPTION_MARKER}")]
    assert_history_valid(state.history)

    nxt = [e async for e in harness.runner.run_turn(TurnRequest(session_id=session_id, text="ok"))]
    assert assert_contract(nxt).message.text == "Sure."
    assert gateway.requests[-1].messages[-2].content[-1].text.endswith(LATE_INTERRUPTION_MARKER)
