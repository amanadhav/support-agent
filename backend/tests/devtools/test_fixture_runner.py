from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path

import pytest

from app.contracts.domain import (
    Channel,
    ChaosFlags,
    Message,
    PendingAction,
    TextBlock,
    Ticket,
)
from app.contracts.events import (
    EVENT_ADAPTER,
    ActionProposed,
    ActionResult,
    EscalationEvent,
    MessageCompleted,
    MessageDelta,
    SessionEvent,
    TraceEvent,
    TurnCompleted,
    TurnStarted,
)
from app.contracts.interfaces import AgentRunner
from app.core.clock import utc_now
from app.core.errors import ConfigurationError
from app.devtools import FixtureRunner
from app.observability import InMemoryTraceStore
from app.sessions import InMemorySessionStore

from .conftest import (
    OUT_OF_SCOPE,
    POLICY,
    TOOL_CHAIN,
    as_json,
    collect,
    copy_fixtures,
    recorded,
    turn,
)

SCENARIO_REQUESTS = {
    "policy_answer": turn(POLICY),
    "tool_chain": turn(TOOL_CHAIN),
    "out_of_scope": turn(OUT_OF_SCOPE),
    "fallback_degraded": turn("How do I rotate my API keys?", chaos=ChaosFlags(llm_all_down=True)),
}


def test_runner_implements_the_protocol(runner: FixtureRunner) -> None:
    assert isinstance(runner, AgentRunner)


@pytest.mark.parametrize("scenario", SCENARIO_REQUESTS)
async def test_every_scenario_replays_as_a_valid_ordered_stream(
    runner: FixtureRunner, scenario: str
) -> None:
    request = SCENARIO_REQUESTS[scenario]
    canonical = recorded(scenario)

    events = await collect(runner.run_turn(request))

    for event in events:
        assert EVENT_ADAPTER.validate_json(event.model_dump_json()) == event
    assert [event.type for event in events] == [event.type for event in canonical]
    assert isinstance(events[0], SessionEvent) and events[0].turn_id is None
    assert isinstance(events[1], TurnStarted) and events[1].user_message.text == request.text
    assert isinstance(events[-1], TurnCompleted) and isinstance(events[-2], TraceEvent)

    turn_ids = {event.turn_id for event in events[1:]}
    assert len(turn_ids) == 1 and next(iter(turn_ids)).startswith("turn_")

    completed = [event for event in events if isinstance(event, MessageCompleted)]
    streamed = "".join(event.text for event in events if isinstance(event, MessageDelta))
    assert len(completed) == 1 and completed[0].message.text == streamed
    assert streamed == canonical[-3].message.text

    assert events[-1].status == canonical[-1].status
    assert events[-1].totals == events[-2].trace.totals == canonical[-1].totals


@pytest.mark.parametrize("scenario", SCENARIO_REQUESTS)
async def test_no_recorded_id_survives_the_replay(runner: FixtureRunner, scenario: str) -> None:
    canonical = recorded(scenario)
    recorded_ids = {canonical[0].session_id, canonical[1].turn_id, canonical[1].user_message.id}
    recorded_ids.add(canonical[-3].message.id)
    recorded_ids.update(call.call_id for call in canonical[-2].trace.llm_calls)
    recorded_ids.update(call.call_id for call in canonical[-2].trace.tool_calls)

    replay = as_json(await collect(runner.run_turn(SCENARIO_REQUESTS[scenario])))

    # Substring search, so derived ids such as tool:<call_id> are covered as well.
    assert [recorded_id for recorded_id in recorded_ids if recorded_id in replay] == []


async def test_new_session_is_created_and_reported_first(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    events = await collect(runner.run_turn(turn(POLICY, session_id="sess_chosen_by_client")))

    session = events[0]
    assert isinstance(session, SessionEvent)
    assert session.session_id.startswith("sess_") and session.session_id != "sess_chosen_by_client"
    assert session.resumed is False and session.customer is None
    assert events[-2].trace.session_id == session.session_id
    assert await sessions.get(session.session_id) is not None


async def test_turn_is_stored_on_the_session(
    runner: FixtureRunner, sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    before = utc_now()
    events = await collect(runner.run_turn(turn(POLICY)))
    trace = events[-2].trace

    state = await sessions.get(events[0].session_id)

    assert state is not None
    user_message, reply = state.transcript
    assert (user_message.role, user_message.text) == ("user", POLICY)
    assert user_message == events[1].user_message
    assert reply == events[-3].message
    assert reply.interrupted is False and [c.n for c in reply.citations] == [1, 2]
    assert before <= user_message.created_at <= reply.created_at <= utc_now()
    assert state.history == [
        Message(role="user", content=[TextBlock(text=POLICY)]),
        Message(role="assistant", content=[TextBlock(text=reply.text)]),
    ]
    assert state.turn_count == 1
    assert state.totals.turns == 1
    assert state.totals.llm_calls == trace.totals.llm_calls == 3
    assert state.totals.cost_usd == trace.totals.cost_usd
    assert state.totals.total_latency_ms == trace.totals.latency_ms

    assert await traces.get(trace.turn_id) == trace
    assert trace.user_text == POLICY and trace.assistant_text == reply.text
    assert trace.started_at == user_message.created_at and trace.ended_at == reply.created_at


async def test_user_message_is_visible_while_the_turn_is_still_running(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    stream = runner.run_turn(turn(POLICY))
    session = await anext(stream)
    await anext(stream)  # turn.started

    state = await sessions.get(session.session_id)

    assert state is not None and [m.text for m in state.transcript] == [POLICY]
    assert state.turn_count == 0
    await stream.aclose()


async def test_tool_chain_stores_the_customer_and_the_pending_action(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    before = utc_now()
    events = await collect(runner.run_turn(turn(TOOL_CHAIN)))

    state = await sessions.get(events[0].session_id)

    assert state is not None and state.customer is not None
    assert (state.customer.customer_id, state.customer.subscription_status) == ("cus_bob", "active")
    proposed = next(event.action for event in events if isinstance(event, ActionProposed))
    assert state.pending_action == proposed
    assert proposed.proposed_turn == 1
    assert before <= proposed.created_at <= utc_now()
    assert proposed.expires_at == proposed.created_at + timedelta(minutes=10)


async def test_second_turn_resumes_the_session_and_accumulates_totals(
    runner: FixtureRunner, sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    first = await collect(runner.run_turn(turn(POLICY)))
    session_id = first[0].session_id

    second = await collect(runner.run_turn(turn(TOOL_CHAIN, session_id=session_id)))

    assert second[0].session_id == session_id and second[0].resumed is True
    assert second[1].turn_id != first[1].turn_id
    proposed = next(event.action for event in second if isinstance(event, ActionProposed))
    assert proposed.proposed_turn == 2

    state = await sessions.get(session_id)
    assert state is not None
    assert [m.role for m in state.transcript] == ["user", "assistant", "user", "assistant"]
    assert state.turn_count == 2 and state.totals.turns == 2
    assert state.totals.llm_calls == first[-1].totals.llm_calls + second[-1].totals.llm_calls
    assert state.totals.tool_calls == 5
    stored = await traces.list_for_session(session_id)
    assert [t.turn_id for t in stored] == [first[1].turn_id, second[1].turn_id]


async def test_session_event_carries_the_known_customer(runner: FixtureRunner) -> None:
    first = await collect(runner.run_turn(turn(TOOL_CHAIN)))

    second = await collect(runner.run_turn(turn(POLICY, session_id=first[0].session_id)))

    assert second[0].customer is not None and second[0].customer.name == "Bob Tran"


async def test_voice_turns_are_labelled_as_voice(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    events = await collect(runner.run_turn(turn(POLICY, channel=Channel.VOICE)))

    assert events[0].channel == events[1].channel == Channel.VOICE
    assert events[1].user_message.channel == Channel.VOICE
    assert events[-3].message.channel == Channel.VOICE
    assert events[-2].trace.channel == Channel.VOICE
    state = await sessions.get(events[0].session_id)
    assert state is not None and {m.channel for m in state.transcript} == {Channel.VOICE}


async def test_one_shot_chaos_flags_on_the_session_apply_once(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    state = await sessions.create()
    state.chaos = ChaosFlags(llm_timeout=True)
    await sessions.save(state)

    first = await collect(runner.run_turn(turn(POLICY, session_id=state.session_id)))
    second = await collect(runner.run_turn(turn(POLICY, session_id=state.session_id)))

    assert [e.type for e in first] == [e.type for e in recorded("fallback_degraded")]
    assert [e.type for e in second] == [e.type for e in recorded("policy_answer")]
    stored = await sessions.get(state.session_id)
    assert stored is not None and stored.chaos == ChaosFlags()


async def test_sticky_chaos_flags_stay_until_changed(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    state = await sessions.create()
    state.chaos = ChaosFlags(llm_rate_limit=True, sticky=True)
    await sessions.save(state)

    for _ in range(2):
        events = await collect(runner.run_turn(turn(POLICY, session_id=state.session_id)))
        assert any(event.type == "fallback" for event in events)

    stored = await sessions.get(state.session_id)
    assert stored is not None and stored.chaos == ChaosFlags(llm_rate_limit=True, sticky=True)


async def test_chaos_in_the_request_overrides_the_session_for_one_turn(
    runner: FixtureRunner, sessions: InMemorySessionStore
) -> None:
    state = await sessions.create()
    state.chaos = ChaosFlags(llm_all_down=True, sticky=True)
    await sessions.save(state)

    calm = turn(OUT_OF_SCOPE, session_id=state.session_id, chaos=ChaosFlags())
    events = await collect(runner.run_turn(calm))

    assert events[-1].status == "declined"
    stored = await sessions.get(state.session_id)
    assert stored is not None and stored.chaos.llm_all_down is True


async def test_turns_on_one_session_run_one_after_the_other(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    runner = FixtureRunner(session_store=sessions, trace_store=traces, speed=0.01)
    session_id = (await sessions.create()).session_id

    await asyncio.gather(
        collect(runner.run_turn(turn(POLICY, session_id=session_id))),
        collect(runner.run_turn(turn(OUT_OF_SCOPE, session_id=session_id))),
    )

    state = await sessions.get(session_id)
    assert state is not None and state.turn_count == 2
    turn_of_message = [m.turn_id for m in state.transcript]
    assert turn_of_message[0] == turn_of_message[1] != turn_of_message[2] == turn_of_message[3]
    assert [m.role for m in state.transcript] == ["user", "assistant", "user", "assistant"]


async def test_events_are_paced_by_the_recorded_gaps_scaled_by_speed(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    recorded_seconds = 0.4  # sum of the gaps in out_of_scope up to message.completed
    runner = FixtureRunner(session_store=sessions, trace_store=traces, speed=1.0)

    started = time.perf_counter()
    await collect(runner.run_turn(turn(OUT_OF_SCOPE)))
    elapsed = time.perf_counter() - started

    # A generous lower bound: timers may fire a little early on coarse clocks.
    assert elapsed >= recorded_seconds * 0.6


async def test_speed_zero_replays_a_ten_second_recording_at_once(runner: FixtureRunner) -> None:
    request = turn("anything", chaos=ChaosFlags(llm_timeout=True))

    async with asyncio.timeout(2):
        events = await collect(runner.run_turn(request))

    assert any(event.type == "fallback" for event in events)
    assert events[-1].type == "turn.completed"


def test_negative_speed_is_rejected(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore
) -> None:
    with pytest.raises(ValueError, match="speed"):
        FixtureRunner(session_store=sessions, trace_store=traces, speed=-1)


def test_missing_fixtures_are_a_configuration_error(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore, tmp_path: Path
) -> None:
    with pytest.raises(ConfigurationError, match="export_contracts"):
        FixtureRunner(session_store=sessions, trace_store=traces, fixtures_dir=tmp_path)


async def test_escalations_and_action_results_update_the_session(
    sessions: InMemorySessionStore, traces: InMemoryTraceStore, tmp_path: Path
) -> None:
    canonical = recorded("out_of_scope")
    turn_id = canonical[1].turn_id
    created_at = canonical[1].user_message.created_at
    action = PendingAction(
        action_id="act_recorded",
        action="extend_trial",
        summary="Extend the trial by 7 days",
        proposed_turn=1,
        created_at=created_at,
    )
    ticket = Ticket(
        ticket_id="tkt_1", reason="handoff", summary="Wants a human", created_at=created_at
    )
    extra = [
        ActionProposed(turn_id=turn_id, action=action),
        ActionResult(
            turn_id=turn_id, action_id="act_recorded", action="extend_trial", status="executed"
        ),
        EscalationEvent(turn_id=turn_id, ticket=ticket),
    ]
    for event in extra:
        event.ts = canonical[-4].ts
    stream = [*canonical[:-3], *extra, *canonical[-3:]]
    fixtures_dir = copy_fixtures(tmp_path)
    (fixtures_dir / "out_of_scope.jsonl").write_text(
        "\n".join(event.model_dump_json() for event in stream), encoding="utf-8"
    )
    runner = FixtureRunner(
        session_store=sessions, trace_store=traces, speed=0, fixtures_dir=fixtures_dir
    )

    events = await collect(runner.run_turn(turn(OUT_OF_SCOPE)))

    proposed = next(e for e in events if isinstance(e, ActionProposed))
    result = next(e for e in events if isinstance(e, ActionResult))
    assert proposed.action.action_id == result.action_id != "act_recorded"
    assert proposed.action.expires_at is None
    state = await sessions.get(events[0].session_id)
    assert state is not None
    assert state.pending_action is None
    assert [t.ticket_id for t in state.tickets] == ["tkt_1"]
    assert state.tickets[0].created_at > created_at
