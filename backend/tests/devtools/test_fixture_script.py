from __future__ import annotations

import pytest

from app.contracts.events import MessageDelta, StepEvent, ToolFinished, ToolStarted, TurnStarted
from app.devtools.fixture_runner import FIXTURES_DIR
from app.devtools.fixture_script import Fixture

from .conftest import as_json, recorded


def load(scenario: str) -> Fixture:
    return Fixture.load(FIXTURES_DIR / f"{scenario}.jsonl")


def test_script_covers_the_turn_between_session_and_reply() -> None:
    canonical = recorded("policy_answer")

    script = load("policy_answer").instantiate(session_id="sess_new", turn_id="turn_new")

    assert isinstance(script.events[0], TurnStarted) and script.events[0] is script.turn_started
    assert [e.type for e in script.events] == [e.type for e in canonical[1:-3]]
    assert script.reply.text == canonical[-3].message.text
    assert script.trace.totals == canonical[-2].trace.totals


def test_delays_are_the_recorded_gaps_before_each_event() -> None:
    canonical = recorded("fallback_degraded")

    script = load("fallback_degraded").instantiate(session_id="sess_new", turn_id="turn_new")

    gaps = [after.ts - before.ts for before, after in zip(canonical, canonical[1:], strict=False)]
    assert script.delays_ms == gaps[: len(script.events)]
    assert script.reply_delay_ms == gaps[len(script.events)]
    assert 8000.0 in script.delays_ms  # the recorded model timeout


def test_events_are_left_for_the_transport_to_stamp() -> None:
    script = load("policy_answer").instantiate(session_id="sess_new", turn_id="turn_new")

    assert {(event.seq, event.ts) for event in script.events} == {(0, 0.0)}


def test_session_and_turn_ids_are_replaced_everywhere() -> None:
    script = load("tool_chain").instantiate(session_id="sess_new", turn_id="turn_new")

    assert {event.turn_id for event in script.events} == {"turn_new"}
    assert script.turn_started.user_message.turn_id == "turn_new"
    assert script.reply.turn_id == "turn_new"
    assert (script.trace.session_id, script.trace.turn_id) == ("sess_new", "turn_new")
    assert "sess_demo_tools" not in as_json(script.events)
    assert "turn_tools_1" not in script.trace.model_dump_json()


def test_message_call_and_action_ids_are_fresh_and_consistent() -> None:
    script = load("tool_chain").instantiate(session_id="sess_new", turn_id="turn_new")

    started = [e.call_id for e in script.events if isinstance(e, ToolStarted)]
    finished = [e.record.call_id for e in script.events if isinstance(e, ToolFinished)]
    tool_steps = {e.step_id for e in script.events if isinstance(e, StepEvent) and e.kind == "tool"}
    assert len(set(started)) == 5 and started == finished
    assert all(call_id.startswith("call_") and len(call_id) == 21 for call_id in started)
    assert tool_steps == {f"tool:{call_id}" for call_id in started}
    assert [call.call_id for call in script.trace.tool_calls] == started
    assert {f"span_tool:{call_id}" for call_id in started} <= {
        span.span_id for span in script.trace.spans
    }

    delta_ids = {e.message_id for e in script.events if isinstance(e, MessageDelta)}
    assert delta_ids == {script.reply.id}
    assert script.reply.id != script.turn_started.user_message.id

    action = next(e.action for e in script.events if e.type == "action.proposed")
    proposing_call = next(
        e.record
        for e in script.events
        if isinstance(e, ToolFinished)
        if e.record.name == "execute_action"
    )
    assert action.action_id.startswith("act_") and action.action_id != "act_refund_1"
    assert proposing_call.output == {"action_id": action.action_id, "needs_confirmation": True}


def test_every_instantiation_gets_its_own_ids() -> None:
    fixture = load("tool_chain")

    first = fixture.instantiate(session_id="sess_a", turn_id="turn_a")
    second = fixture.instantiate(session_id="sess_b", turn_id="turn_b")

    assert first.reply.id != second.reply.id
    assert first.trace.tool_calls[0].call_id != second.trace.tool_calls[0].call_id


def test_only_ids_change_content_is_replayed_verbatim() -> None:
    canonical = recorded("tool_chain")

    script = load("tool_chain").instantiate(session_id="sess_new", turn_id="turn_new")

    assert script.reply.text == canonical[-3].message.text
    assert script.turn_started.user_message.text == canonical[1].user_message.text
    customer = next(e.customer for e in script.events if e.type == "customer.updated")
    assert customer.customer_id == "cus_bob" and customer.email == "bob@startup.example"


@pytest.mark.parametrize(
    "drop",
    ["session", "turn.started", "message.completed", "trace", "turn.completed"],
)
def test_fixture_without_the_required_shape_is_rejected(drop: str) -> None:
    lines = [e.model_dump_json() for e in recorded("out_of_scope") if e.type != drop]

    with pytest.raises(ValueError, match="broken"):
        Fixture("broken", lines)


def test_fixture_with_two_replies_is_rejected() -> None:
    canonical = recorded("out_of_scope")
    lines = [e.model_dump_json() for e in [*canonical[:-3], canonical[-3], *canonical[-3:]]]

    with pytest.raises(ValueError, match="one message.completed"):
        Fixture("broken", lines)
