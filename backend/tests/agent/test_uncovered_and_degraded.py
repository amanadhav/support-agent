"""Unanswerable policy questions end in a ticket, and degraded mode quotes cleanly."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from app.agent import prompts
from app.contracts.domain import Channel
from app.contracts.events import EscalationEvent, GuardrailEvent, VerificationEvent
from app.contracts.llm import LLMUnavailable

from .conftest import (
    FakeRetriever,
    Harness,
    ScriptedGateway,
    answer,
    assert_contract,
    chunk,
    intent,
    of_type,
    retrieval,
    tool_calls,
)

MakeHarness = Callable[..., Harness]
UNCITED = (
    "Our policy does not say whether Nimbus offers a nonprofit discount. "
    "Would you like me to open a ticket?"
)


# --------------------------------------------------------------------------- prompt layer


def test_system_prompt_tells_the_model_to_escalate_uncovered_policy_questions() -> None:
    rule = " ".join(prompts.SYSTEM_PROMPT.split())
    assert "do not guess" in rule
    assert "call escalate_to_human in the same turn" in rule
    assert "Do not only offer to escalate" in rule


async def test_policy_turns_carry_the_escalation_note(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway(
        [answer("Pro charges can be refunded within 30 days [1].")],
        intent=[intent("policy_question")],
    )
    await make_harness(gateway).run("Can I get a refund?")

    assert prompts.UNCOVERED_POLICY_NOTE in (gateway.requests[0].context or "")


async def test_account_turns_do_not_carry_the_escalation_note(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway(
        [answer("Please share the email on the account.")], intent=[intent("account_info")]
    )
    await make_harness(gateway).run("What plan am I on?")

    assert prompts.UNCOVERED_POLICY_NOTE not in (gateway.requests[0].context or "")


# --------------------------------------------------------------------------- backstop


async def test_uncited_policy_answer_is_escalated_with_a_ticket(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway([answer(UNCITED)], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("medium")))

    events = await harness.run("Do you offer a nonprofit discount?")

    completed = assert_contract(events)
    assert events[-1].status == "escalated"
    assert [name for name, _, _ in harness.tools.calls] == ["escalate_to_human"]
    (escalation,) = of_type(events, EscalationEvent)
    assert escalation.ticket.ticket_id == "TCK-1001"
    (guardrail,) = of_type(events, GuardrailEvent)
    assert (guardrail.record.kind, guardrail.record.outcome) == ("low_confidence", "escalated")
    text = completed.message.text
    assert text.startswith(UNCITED)
    assert text.endswith(prompts.uncovered_policy_sentence("TCK-1001"))
    assert text.count("TCK-1001") == 1
    assert completed.message.citations == []
    state = await harness.session(events[0].session_id)
    assert [t.ticket_id for t in state.tickets] == ["TCK-1001"]
    assert state.history[-1].role == "assistant"
    trace = await harness.traces.get(events[1].turn_id)
    assert trace is not None and trace.status == "escalated"


async def test_cited_policy_answer_is_not_escalated(make_harness: MakeHarness) -> None:
    cited = "Pro charges can be refunded within 30 days [1]."
    gateway = ScriptedGateway([answer(cited)], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("medium")))

    events = await harness.run("Can I get a refund?")

    completed = assert_contract(events)
    assert events[-1].status == "completed"
    assert completed.message.text == cited
    assert harness.tools.calls == []
    assert of_type(events, EscalationEvent) == []


async def test_model_escalation_is_not_duplicated(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway(
        [
            tool_calls(("call_e", "escalate_to_human", {"reason": "r", "summary": "s"})),
            answer("Our policy does not cover that. Your ticket is TCK-1001."),
        ],
        intent=[intent("policy_question")],
    )
    harness = make_harness(gateway, FakeRetriever(retrieval("medium")))

    events = await harness.run("Are you HIPAA compliant?")

    completed = assert_contract(events)
    assert events[-1].status == "escalated"
    assert len(of_type(events, EscalationEvent)) == 1
    assert of_type(events, GuardrailEvent) == []
    assert completed.message.text.count("TCK-1001") == 1


@pytest.mark.parametrize("category", ["chitchat", "account_info", "account_action"])
async def test_uncited_non_policy_answers_are_not_escalated(
    make_harness: MakeHarness, category: str
) -> None:
    reply = "Happy to help. What is the email on the account?"
    gateway = ScriptedGateway([answer(reply)], intent=[intent(category)])
    harness = make_harness(gateway, FakeRetriever(retrieval("medium")))

    events = await harness.run("Hello there")

    completed = assert_contract(events)
    assert completed.message.text == reply
    assert harness.tools.calls == []
    assert events[-1].status == "completed"


async def test_spoken_policy_answers_are_not_escalated(make_harness: MakeHarness) -> None:
    spoken = "Pro charges can be refunded within thirty days."
    gateway = ScriptedGateway([answer(spoken)], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("medium")))

    events = await harness.run("Can I get a refund?", channel=Channel.VOICE)

    assert assert_contract(events).message.text == spoken
    assert harness.tools.calls == []


async def test_uncited_answer_is_escalated_instead_of_verified(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway([answer(UNCITED)], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("medium")))

    events = await harness.run("Do you offer a nonprofit discount?")

    # No tool call and no cited passage: nothing the verifier could check. The uncited
    # backstop escalates the answer instead.
    (verification,) = of_type(events, VerificationEvent)
    assert verification.record.verdict == "skipped"
    assert events[-1].status == "escalated"


# --------------------------------------------------------------------------- degraded mode

LIST_PASSAGE = (
    "1. Tell support which charge the request is about.\n"
    "2. Verify identity with the account email and PIN digits.\n"
    "3. The agent checks the charge date against the refund windows."
)
WINDOW_PASSAGE = (
    "Pro monthly and annual charges can be refunded in full within 30 days of the charge. "
    "After 30 days, monthly charges are not refundable."
)


def degraded_hits():
    # Listed out of rank order: the quote must follow rank, not list position.
    procedure = chunk(1, LIST_PASSAGE).model_copy(update={"rank": 2})
    window = chunk(2, WINDOW_PASSAGE).model_copy(update={"rank": 1})
    return [procedure, window]


async def test_degraded_reply_quotes_the_top_ranked_passage(make_harness: MakeHarness) -> None:
    gateway = ScriptedGateway([LLMUnavailable("all down")], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("high", degraded_hits())))

    events = await harness.run("How long do I have to request a refund?")

    completed = assert_contract(events)
    text = completed.message.text
    assert "refunded in full within 30 days" in text
    assert "Tell support which charge" not in text
    assert [c.chunk_id for c in completed.message.citations] == ["chunk_2"]
    assert "[2]" in text
    assert "open a ticket" in text


async def test_degraded_reply_quotes_every_line(make_harness: MakeHarness) -> None:
    hits = [chunk(1, LIST_PASSAGE)]
    gateway = ScriptedGateway([LLMUnavailable("all down")], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("high", hits)))

    events = await harness.run("How do I request a refund?")

    text = assert_contract(events).message.text
    intro, quote, offer = text.split("\n\n")
    assert intro.endswith("passage from our policies:")
    lines = quote.splitlines()
    assert len(lines) == 3
    assert all(line.startswith("> ") for line in lines)
    assert lines[-1].endswith("[1]")
    assert offer.startswith("If this does not answer your question")


async def test_degraded_excerpt_is_trimmed_on_a_boundary(make_harness: MakeHarness) -> None:
    long_text = "\n".join(
        f"{n}. Step {n} of the refund process has several words in it." for n in range(1, 20)
    )
    gateway = ScriptedGateway([LLMUnavailable("all down")], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("high", [chunk(1, long_text)])))

    events = await harness.run("How do I request a refund?")

    quote = assert_contract(events).message.text.split("\n\n")[1]
    lines = quote.splitlines()
    assert all(line.startswith("> ") for line in lines)
    assert len(quote) < 500
    # Every quoted line is a whole line of the passage.
    assert all(line.removeprefix("> ").removesuffix(" [1]") in long_text for line in lines)
    assert lines[-1].removeprefix("> ").removesuffix(" [1]").endswith(".")


async def test_degraded_voice_reply_is_plain_text(make_harness: MakeHarness) -> None:
    hits = [chunk(1, "**Refunds**\n" + LIST_PASSAGE)]
    gateway = ScriptedGateway([LLMUnavailable("all down")], intent=[intent("policy_question")])
    harness = make_harness(gateway, FakeRetriever(retrieval("high", hits)))

    events = await harness.run("How do I request a refund?", channel=Channel.VOICE)

    text = assert_contract(events).message.text
    assert "\n" not in text
    for token in (">", "**", "[1]", "1.", "2."):
        assert token not in text
    assert "Refunds. Tell support which charge the request is about." in text
    assert text.endswith("I can also open a ticket so a specialist follows up.")
