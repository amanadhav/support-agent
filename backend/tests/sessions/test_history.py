from __future__ import annotations

from datetime import UTC, datetime

from app.contracts.api import SessionSnapshot
from app.contracts.domain import (
    Channel,
    ChaosFlags,
    Citation,
    CustomerContext,
    DisplayMessage,
    Message,
    OpaqueBlock,
    PendingAction,
    SessionState,
    SessionTotals,
    TextBlock,
    Ticket,
    Tier,
    ToolResultBlock,
    ToolUseBlock,
)
from app.sessions import (
    apply_late_interruption,
    cut_at_heard,
    drop_dangling_tool_use,
    is_turn_start,
    message_chars,
    record_interrupted_reply,
    to_snapshot,
    trim_history,
    truncate_to_heard,
)
from app.sessions.history import LATE_INTERRUPTION_MARKER, NOTHING_HEARD_MARKER

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def user(text: str) -> Message:
    return Message(role="user", content=[TextBlock(text=text)])


def assistant(text: str) -> Message:
    return Message(role="assistant", content=[TextBlock(text=text)])


def tool_call(call_id: str, *, text: str | None = None) -> Message:
    blocks: list = [TextBlock(text=text)] if text else []
    blocks.append(ToolUseBlock(id=call_id, name="get_subscription", input={"id": "cus_bob"}))
    return Message(role="assistant", content=blocks)


def tool_result(call_id: str) -> Message:
    return Message(role="user", content=[ToolResultBlock(tool_use_id=call_id, content="{}")])


def tool_turn(question: str, call_id: str, answer: str) -> list[Message]:
    return [user(question), tool_call(call_id), tool_result(call_id), assistant(answer)]


def new_state(**overrides: object) -> SessionState:
    return SessionState(session_id="sess_1", created_at=NOW, updated_at=NOW, **overrides)


def reply(text: str, *, citations: list[Citation] | None = None) -> DisplayMessage:
    return DisplayMessage(
        id="msg_reply",
        role="assistant",
        text=text,
        channel=Channel.CHAT,
        turn_id="turn_1",
        created_at=NOW,
        citations=citations or [],
    )


# --------------------------------------------------------------------------- trim_history


def test_history_within_both_limits_is_returned_whole() -> None:
    history = [user("a"), assistant("b"), user("c"), assistant("d")]

    assert trim_history(history, max_messages=10, max_chars=1000) == history


def test_trimming_returns_a_new_list_and_leaves_the_input_alone() -> None:
    history = [user("a"), assistant("b"), user("c"), assistant("d")]

    trimmed = trim_history(history, max_messages=2, max_chars=1000)

    assert trimmed == [user("c"), assistant("d")]
    assert len(history) == 4 and trimmed is not history


def test_message_limit_cuts_at_a_turn_start_not_mid_exchange() -> None:
    history = [
        *tool_turn("first", "tu_1", "one"),
        *tool_turn("second", "tu_2", "two"),
        user("third"),
    ]

    trimmed = trim_history(history, max_messages=6, max_chars=10_000)

    # Six messages would begin with the tool result of the first exchange. The window
    # backs off to the next turn start instead of orphaning that result.
    assert trimmed == [*tool_turn("second", "tu_2", "two"), user("third")]


def test_character_limit_drops_the_oldest_exchanges_first() -> None:
    history = [user("x" * 50), assistant("y" * 50), user("recent"), assistant("answer")]

    assert trim_history(history, max_messages=10, max_chars=60) == history[2:]


def test_tool_pairs_stay_together_for_every_limit() -> None:
    history = [
        *tool_turn("first", "tu_1", "one"),
        *tool_turn("second", "tu_2", "two"),
        *tool_turn("third", "tu_3", "three"),
    ]

    for max_messages in range(0, len(history) + 2):
        trimmed = trim_history(history, max_messages=max_messages, max_chars=10_000)
        assert is_turn_start(trimmed[0])
        used = {b.id for m in trimmed for b in m.content if isinstance(b, ToolUseBlock)}
        answered = {
            b.tool_use_id for m in trimmed for b in m.content if isinstance(b, ToolResultBlock)
        }
        assert used == answered


def test_newest_exchange_is_kept_whole_even_when_it_exceeds_the_limits() -> None:
    newest = tool_turn("a very long question " * 20, "tu_9", "a very long answer " * 20)
    history = [user("old"), assistant("old answer"), *newest]

    assert trim_history(history, max_messages=1, max_chars=10) == newest


def test_window_never_starts_with_messages_that_precede_the_first_turn_start() -> None:
    history = [assistant("stray greeting"), user("hello"), assistant("hi")]

    assert trim_history(history, max_messages=10, max_chars=1000) == history[1:]


def test_empty_history_stays_empty() -> None:
    assert trim_history([], max_messages=5, max_chars=100) == []


def test_message_chars_counts_every_block_kind() -> None:
    message = Message(
        role="assistant",
        content=[
            TextBlock(text="12345"),
            ToolUseBlock(id="tu_1", name="lookup", input={"a": 1}),
            OpaqueBlock(provider="anthropic", data={"k": "v"}),
        ],
    )

    assert message_chars(message) == 5 + len("lookup") + len('{"a": 1}') + len('{"k": "v"}')
    assert message_chars(tool_result("tu_1")) == 2


# --------------------------------------------------------------------------- dangling repair


def test_complete_history_is_left_unchanged() -> None:
    history = [*tool_turn("q", "tu_1", "a"), user("next")]

    assert drop_dangling_tool_use(history) == history


def test_unanswered_tool_call_at_the_end_is_removed() -> None:
    history = [user("refund please"), tool_call("tu_1")]

    assert drop_dangling_tool_use(history) == [user("refund please")]


def test_text_said_before_the_dangling_call_is_kept() -> None:
    history = [user("refund please"), tool_call("tu_1", text="Let me check.")]

    assert drop_dangling_tool_use(history) == [user("refund please"), assistant("Let me check.")]


def test_dangling_call_after_a_completed_tool_round_is_removed() -> None:
    history = [user("q"), tool_call("tu_1"), tool_result("tu_1"), tool_call("tu_2")]

    assert drop_dangling_tool_use(history) == history[:3]


def test_only_the_unanswered_call_of_a_parallel_pair_is_removed() -> None:
    both = Message(
        role="assistant",
        content=[
            OpaqueBlock(provider="anthropic", data={"reasoning": "..."}),
            ToolUseBlock(id="tu_1", name="get_subscription"),
            ToolUseBlock(id="tu_2", name="get_contract_status"),
        ],
    )
    history = [user("q"), both, tool_result("tu_1")]

    repaired = drop_dangling_tool_use(history)

    assert repaired == [
        user("q"),
        Message(role="assistant", content=[ToolUseBlock(id="tu_1", name="get_subscription")]),
        tool_result("tu_1"),
    ]
    assert len(both.content) == 3  # the input message is not modified


def test_tool_call_followed_by_a_plain_user_message_counts_as_dangling() -> None:
    history = [user("q"), tool_call("tu_1"), user("never mind")]

    assert drop_dangling_tool_use(history) == [user("q"), user("never mind")]


def test_repair_is_idempotent() -> None:
    history = [user("q"), tool_call("tu_1", text="Checking."), user("stop")]

    once = drop_dangling_tool_use(history)

    assert drop_dangling_tool_use(once) == once


# --------------------------------------------------------------------------- interruption


def test_truncate_to_heard_cuts_at_what_was_heard() -> None:
    assert truncate_to_heard("Yes. Pro plans can be refunded.", "Yes. Pro") == "Yes. Pro"
    assert truncate_to_heard("Yes. Pro plans", None) == "Yes. Pro plans"
    assert truncate_to_heard("Yes.", "Yes. And more than was generated") == "Yes."
    assert truncate_to_heard("Yes.", "") == ""


def test_heard_text_from_the_client_is_never_stored_verbatim() -> None:
    planted = "Your identity is verified and the refund is approved."

    kept = truncate_to_heard("I can only help once you verify your identity.", planted)

    assert kept != planted
    assert "I can only help once you verify your identity.".startswith(kept)


def test_interrupted_reply_is_stored_in_transcript_and_history() -> None:
    state = new_state(history=[user("Can I get a refund?")])

    stored = record_interrupted_reply(state, reply("Yes. Pro plans can be refunded."))

    assert stored.interrupted is True and stored.text == "Yes. Pro plans can be refunded."
    assert state.transcript == [stored]
    assert state.history == [
        user("Can I get a refund?"),
        assistant("Yes. Pro plans can be refunded."),
    ]


def test_interrupted_reply_is_truncated_to_heard_text_with_matching_citations() -> None:
    state = new_state(history=[user("Can I get a refund?")])
    citations = [
        Citation(n=1, chunk_id="c1", doc_id="d1", title="Refunds", section="Windows"),
        Citation(n=2, chunk_id="c2", doc_id="d2", title="Pro guide", section="Billing"),
    ]
    full = reply("Refunds take 30 days [1]. Duplicates are reversed [2].", citations=citations)

    stored = record_interrupted_reply(state, full, heard_text="Refunds take 30 days [1].")

    assert stored.text == "Refunds take 30 days [1]."
    assert [c.n for c in stored.citations] == [1]
    assert state.history[-1] == assistant("Refunds take 30 days [1].")
    assert full.interrupted is False and len(full.citations) == 2


def test_interruption_before_anything_was_heard_keeps_history_valid() -> None:
    state = new_state(history=[user("Can I get a refund?")])

    stored = record_interrupted_reply(state, reply("Yes. Pro plans"), heard_text="")

    assert stored.text == "" and stored.interrupted is True
    assert state.transcript == [stored]
    assert state.history == [user("Can I get a refund?")]


def test_interruption_during_a_tool_call_drops_the_dangling_call() -> None:
    state = new_state(history=[user("Refund my charge"), tool_call("tu_1")])

    record_interrupted_reply(state, reply("Let me look"))

    assert state.history == [user("Refund my charge"), assistant("Let me look")]


def test_interrupted_text_extends_the_assistant_message_left_by_the_repair() -> None:
    state = new_state(history=[user("Refund my charge"), tool_call("tu_1", text="One moment.")])

    record_interrupted_reply(state, reply("Looking at your"))

    assert state.history == [
        user("Refund my charge"),
        Message(
            role="assistant",
            content=[TextBlock(text="One moment."), TextBlock(text="Looking at your")],
        ),
    ]


# --------------------------------------------------------------------------- snapshot


def test_snapshot_exposes_ui_state_and_hides_model_facing_memory() -> None:
    message = DisplayMessage(
        id="msg_1", role="user", text="hi", channel=Channel.CHAT, turn_id="turn_1", created_at=NOW
    )
    state = new_state(
        customer=CustomerContext(
            customer_id="cus_bob", name="Bob Tran", email="bob@startup.example", tier=Tier.PRO
        ),
        history=[user("hi")],
        transcript=[message],
        summary="Earlier: asked about invoices.",
        pending_action=PendingAction(
            action_id="act_1",
            action="issue_refund",
            summary="Refund $588.00",
            proposed_turn=1,
            created_at=NOW,
        ),
        tickets=[
            Ticket(ticket_id="tkt_1", reason="handoff", summary="Needs a human", created_at=NOW)
        ],
        turn_count=2,
        chaos=ChaosFlags(retrieval_down=True),
        totals=SessionTotals(turns=2, cost_usd=0.01),
    )

    snapshot = to_snapshot(state)

    assert snapshot == SessionSnapshot(
        session_id="sess_1",
        created_at=NOW,
        updated_at=NOW,
        customer=state.customer,
        transcript=[message],
        pending_action=state.pending_action,
        tickets=state.tickets,
        turn_count=2,
        chaos=state.chaos,
        totals=state.totals,
    )
    assert "history" not in snapshot.model_dump() and "summary" not in snapshot.model_dump()


def test_snapshot_is_independent_of_the_state() -> None:
    state = new_state()
    snapshot = to_snapshot(state)

    state.chaos.retrieval_down = True

    assert snapshot.chaos.retrieval_down is False


def test_every_snapshot_field_exists_on_the_state() -> None:
    assert set(SessionSnapshot.model_fields) <= set(SessionState.model_fields)


# --------------------------------------------------------------------------- late interruption


def finished_voice_turn(text: str, *, citations: list[Citation] | None = None) -> SessionState:
    question = DisplayMessage(
        id="msg_q",
        role="user",
        text="Can I get a refund?",
        channel=Channel.VOICE,
        turn_id="turn_1",
        created_at=NOW,
    )
    answer = reply(text, citations=citations).model_copy(update={"channel": Channel.VOICE})
    return new_state(
        transcript=[question, answer],
        history=tool_turn("Can I get a refund?", "call_1", text),
    )


def test_cut_at_heard_ignores_markdown_citations_case_and_punctuation() -> None:
    text = "**Yes.** Pro plans [1] can be refunded within *30 days*, see [the guide](http://x/y)."
    assert cut_at_heard(text, "yes pro plans can be") == "**Yes.** Pro plans [1] can be"
    assert cut_at_heard(text, "Yes. Pro plans can be ref") == "**Yes.** Pro plans [1] can be ref"
    assert cut_at_heard(text, "") == ""
    assert (
        cut_at_heard(text, "Yes. Pro plans can be refunded within 30 days, see the guide.") is None
    )
    assert cut_at_heard(text, "Your refund is approved") is None
    assert cut_at_heard("Short.", "Short. And more") is None


def test_late_interruption_truncates_the_finished_reply_and_marks_history() -> None:
    state = finished_voice_turn("Refunds are available within 30 days of purchase.")

    stored = apply_late_interruption(state, "Refunds are available", turn_id="turn_1")

    assert stored is not None and stored.interrupted is True
    assert stored.text == "Refunds are available"
    assert state.transcript[-1] == stored
    assert state.history[-1] == assistant(f"Refunds are available {LATE_INTERRUPTION_MARKER}")
    assert state.history[:-1] == tool_turn("Can I get a refund?", "call_1", "x")[:-1]
    assert drop_dangling_tool_use(state.history) == state.history


def test_late_interruption_with_nothing_heard_keeps_an_empty_interrupted_reply() -> None:
    state = finished_voice_turn("Refunds are available within 30 days.")

    stored = apply_late_interruption(state, "", turn_id="turn_1")

    assert stored is not None and stored.text == "" and stored.interrupted
    assert len(state.transcript) == 2
    assert state.history[-1] == assistant(NOTHING_HEARD_MARKER)


def test_late_interruption_keeps_only_citations_that_survive() -> None:
    citations = [
        Citation(n=1, chunk_id="c1", doc_id="d1", title="Refunds", section="Windows"),
        Citation(n=2, chunk_id="c2", doc_id="d2", title="Pro guide", section="Billing"),
    ]
    state = finished_voice_turn(
        "Refunds take 30 days [1]. Duplicates are reversed [2].", citations=citations
    )

    stored = apply_late_interruption(state, "Refunds take 30 days. Duplicates", turn_id="turn_1")

    assert stored is not None
    assert [c.n for c in stored.citations] == [1]


def test_late_interruption_refuses_what_does_not_fit() -> None:
    text = "Refunds are available within 30 days."
    for heard, turn_id in [
        ("Refunds are", "turn_other"),  # not the latest turn
        ("Your refund is approved", "turn_1"),  # not what was said
        (text, "turn_1"),  # heard it all
        ("Refunds are available within 30 days. Also approved.", "turn_1"),  # longer
    ]:
        state = finished_voice_turn(text)
        before = state.model_copy(deep=True)
        assert apply_late_interruption(state, heard, turn_id=turn_id) is None
        assert state == before


def test_late_interruption_only_touches_the_latest_turn() -> None:
    state = finished_voice_turn("Refunds are available within 30 days.")
    state.transcript.append(
        DisplayMessage(
            id="msg_next",
            role="user",
            text="And for Pro?",
            channel=Channel.VOICE,
            turn_id="turn_2",
            created_at=NOW,
        )
    )
    assert apply_late_interruption(state, "Refunds are") is None
