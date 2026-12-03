"""The offline mock model: determinism, streaming shape, rules, and structured answers."""

from __future__ import annotations

import json
from typing import Any

from app.contracts.domain import Message, TextBlock, ToolResultBlock, ToolUseBlock
from app.contracts.llm import (
    LLMRequest,
    MessageEnd,
    TextDelta,
    ToolSpec,
    ToolUseComplete,
    ToolUseStart,
)
from app.llm.mock import MockProvider, MockReply, MockToolCall, StructuredRegistry
from app.llm.mock.provider import MOCK_MODELS

from .fakes import RecordingSleep, drain

TOOL_NAMES = (
    "verify_identity",
    "get_subscription",
    "get_contract_status",
    "search_tier_docs",
    "execute_action",
    "escalate_to_human",
)
_PROPERTIES = {
    "search_tier_docs": {"query": {"type": "string"}, "tier": {"type": "string"}},
    "escalate_to_human": {
        "reason": {"type": "string"},
        "summary": {"type": "string"},
        "priority": {"type": "string"},
        "category": {"type": "string"},
    },
}
TOOLS = [
    ToolSpec(
        name=name,
        description=f"{name} tool",
        input_schema={"type": "object", "properties": _PROPERTIES.get(name, {})},
    )
    for name in TOOL_NAMES
]
VERIFIED = "customer_id: cus_42\ntier: pro"


def user(text: str) -> Message:
    return Message(role="user", content=[TextBlock(text=text)])


def assistant(text: str) -> Message:
    return Message(role="assistant", content=[TextBlock(text=text)])


def assistant_call(call_id: str, name: str, tool_input: dict[str, Any]) -> Message:
    return Message(
        role="assistant", content=[ToolUseBlock(id=call_id, name=name, input=tool_input)]
    )


def tool_result(call_id: str, data: dict[str, Any]) -> Message:
    block = ToolResultBlock(tool_use_id=call_id, content=json.dumps(data))
    return Message(role="user", content=[block])


def request(messages: list[Message], *, context: str | None = None, **extra: Any) -> LLMRequest:
    return LLMRequest(
        system=extra.pop("system", "You are the Nimbus support agent."),
        context=context,
        messages=messages,
        tools=extra.pop("tools", TOOLS),
        **extra,
    )


async def run(req: LLMRequest, provider: MockProvider | None = None) -> list:
    mock = provider or MockProvider(delay_ms=0)
    return await drain(mock.stream(req, model=MOCK_MODELS.agent))


def end_of(events: list) -> MessageEnd:
    end = events[-1]
    assert isinstance(end, MessageEnd)
    return end


def calls_of(events: list) -> list[tuple[str, dict[str, Any]]]:
    return [(e.block.name, e.block.input) for e in events if isinstance(e, ToolUseComplete)]


def text_of(events: list) -> str:
    return "".join(e.text for e in events if isinstance(e, TextDelta))


# ------------------------------------------------------------------ streaming behaviour


async def test_same_request_gives_identical_events() -> None:
    req = request([user("my email is ada@example.com")])

    first = await run(req)
    second = await run(req)

    assert [e.model_dump() for e in first] == [e.model_dump() for e in second]


async def test_text_streams_in_small_chunks_that_rebuild_the_message() -> None:
    events = await run(request([user("hello")]))

    deltas = [e.text for e in events if isinstance(e, TextDelta)]
    assert len(deltas) > 3
    assert all(len(chunk) < 40 for chunk in deltas)
    end = end_of(events)
    assert end.content == [TextBlock(text="".join(deltas))]
    assert end.stop_reason == "end_turn"


async def test_pacing_sleeps_between_chunks() -> None:
    sleep = RecordingSleep()
    provider = MockProvider(delay_ms=25, sleep=sleep)

    events = await run(request([user("hello")]), provider)

    assert set(sleep.calls) == {0.025}
    assert len(sleep.calls) == len([e for e in events if isinstance(e, TextDelta)])


async def test_usage_is_about_four_characters_per_token() -> None:
    end = end_of(await run(request([user("x" * 400)], tools=[])))

    assert end.record.usage.input_tokens == 100
    assert end.record.usage.output_tokens >= 1
    assert end.record.provider == "mock"
    assert end.record.model == MOCK_MODELS.agent


async def test_system_prompt_is_billed_as_cache_write_then_cache_read() -> None:
    system = "s" * 400
    first = request([user("hello")], tools=[], system=system)
    later = request([user("hello"), assistant("hi"), user("again")], tools=[], system=system)

    first_usage = end_of(await run(first)).record.usage
    later_usage = end_of(await run(later)).record.usage

    assert (first_usage.cache_write_tokens, first_usage.cache_read_tokens) == (100, 0)
    assert (later_usage.cache_write_tokens, later_usage.cache_read_tokens) == (0, 100)


async def test_tool_calls_emit_start_then_complete_with_stable_ids() -> None:
    events = await run(request([user("my email is ada@example.com")]))

    starts = [e for e in events if isinstance(e, ToolUseStart)]
    completes = [e for e in events if isinstance(e, ToolUseComplete)]
    assert [s.id for s in starts] == [c.block.id for c in completes]
    assert starts[0].id.startswith("toolu_mock_")
    assert end_of(events).stop_reason == "tool_use"
    assert end_of(events).content == [completes[0].block]


# ------------------------------------------------------------------ default rules


async def test_email_with_nobody_verified_calls_verify_identity() -> None:
    events = await run(request([user("Hi, my email is ada@example.com, I was charged twice")]))

    assert calls_of(events) == [("verify_identity", {"email": "ada@example.com"})]


async def test_pin_digits_verify_again_with_the_known_email() -> None:
    messages = [
        user("please cancel my subscription, ada@example.com"),
        assistant_call("t1", "verify_identity", {"email": "ada@example.com"}),
        tool_result("t1", {"status": "ok", "customer_id": "cus_42"}),
        assistant("What are your last 2 PIN digits?"),
        user("the last two digits of my pin are 73"),
    ]

    events = await run(request(messages, context=VERIFIED))

    assert calls_of(events) == [
        ("verify_identity", {"email": "ada@example.com", "pin_last2": "73"})
    ]


async def test_account_question_without_verification_asks_for_the_email() -> None:
    events = await run(request([user("What plan am I on?")]))

    assert calls_of(events) == []
    assert "email address" in text_of(events)


async def test_account_question_after_verification_loads_subscription_and_contract() -> None:
    events = await run(request([user("What plan am I on?")], context=VERIFIED))

    assert calls_of(events) == [
        ("get_subscription", {"customer_id": "cus_42"}),
        ("get_contract_status", {"customer_id": "cus_42"}),
    ]


async def test_account_summary_uses_the_tool_results() -> None:
    messages = [
        user("What plan am I on?"),
        Message(
            role="assistant",
            content=[
                ToolUseBlock(id="a", name="get_subscription", input={"customer_id": "cus_42"}),
                ToolUseBlock(id="b", name="get_contract_status", input={"customer_id": "cus_42"}),
            ],
        ),
        Message(
            role="user",
            content=[
                ToolResultBlock(
                    tool_use_id="a", content=json.dumps({"status": "ok", "tier": "pro"})
                ),
                ToolResultBlock(
                    tool_use_id="b", content=json.dumps({"status": "ok", "state": "active"})
                ),
            ],
        ),
    ]

    events = await run(request(messages, context=VERIFIED))

    assert calls_of(events) == []
    assert "pro" in text_of(events)


async def test_refund_request_after_account_load_looks_up_tier_guidance() -> None:
    messages = [
        user("I was charged twice, please refund me"),
        assistant_call("a", "get_subscription", {"customer_id": "cus_42"}),
        tool_result("a", {"status": "ok", "tier": "pro"}),
        assistant_call("b", "get_contract_status", {"customer_id": "cus_42"}),
        tool_result("b", {"status": "ok", "state": "active"}),
    ]

    events = await run(request(messages, context=VERIFIED))

    ((name, tool_input),) = calls_of(events)
    assert name == "search_tier_docs"
    assert tool_input["tier"] == "pro"


async def test_refund_is_proposed_with_the_duplicate_charge_from_tool_results() -> None:
    messages = [
        user("I was charged twice, please refund me"),
        assistant_call("a", "get_subscription", {"customer_id": "cus_42"}),
        tool_result(
            "a",
            {
                "status": "ok",
                "tier": "pro",
                "charges": [
                    {"charge_id": "ch_1", "amount_usd": 49, "date": "2026-01-01"},
                    {"charge_id": "ch_2", "amount_usd": 49, "date": "2026-01-01"},
                ],
            },
        ),
        assistant_call("b", "get_contract_status", {"customer_id": "cus_42"}),
        tool_result("b", {"status": "ok", "state": "active"}),
        assistant_call("g", "search_tier_docs", {"query": "refund"}),
        tool_result("g", {"status": "ok", "results": []}),
    ]

    events = await run(request(messages, context=VERIFIED))

    ((name, tool_input),) = calls_of(events)
    assert name == "execute_action"
    assert tool_input["action"] == "issue_refund"
    assert tool_input["customer_id"] == "cus_42"
    assert tool_input["params"]["charge_id"] == "ch_2"
    assert tool_input["params"]["reason"]


async def test_proposal_is_put_to_the_customer_for_confirmation() -> None:
    proposal = {"action": "reset_password", "customer_id": "cus_42", "params": {}}
    messages = [
        user("I forgot my password"),
        assistant_call("x", "execute_action", proposal),
        tool_result("x", {"status": "needs_confirmation", "summary": "Send a password reset"}),
    ]

    events = await run(request(messages, context=VERIFIED))

    assert calls_of(events) == []
    assert "Send a password reset" in text_of(events)
    assert "go ahead" in text_of(events)


async def test_yes_repeats_the_proposed_action_with_the_same_params() -> None:
    proposal = {
        "action": "issue_refund",
        "customer_id": "cus_42",
        "params": {"charge_id": "ch_2", "reason": "Duplicate charge"},
    }
    messages = [
        user("refund the duplicate charge"),
        assistant_call("x", "execute_action", proposal),
        tool_result("x", {"status": "needs_confirmation"}),
        assistant("Shall I go ahead?"),
        user("Yes, go ahead"),
    ]

    events = await run(request(messages, context=VERIFIED))

    assert calls_of(events) == [("execute_action", proposal)]


async def test_no_drops_the_proposal_without_calling_anything() -> None:
    proposal = {"action": "cancel_subscription", "customer_id": "cus_42", "params": {"reason": "x"}}
    messages = [
        user("cancel my subscription"),
        assistant_call("x", "execute_action", proposal),
        tool_result("x", {"status": "needs_confirmation"}),
        assistant("Shall I go ahead?"),
        user("no"),
    ]

    events = await run(request(messages, context=VERIFIED))

    assert calls_of(events) == []
    assert "not changed anything" in text_of(events)


async def test_request_for_a_human_escalates() -> None:
    events = await run(request([user("I want to talk to a real person")]))

    ((name, tool_input),) = calls_of(events)
    assert name == "escalate_to_human"
    assert tool_input["reason"]
    assert "real person" in tool_input["summary"]


async def test_tool_error_is_explained_with_retry_or_escalate_offer() -> None:
    messages = [
        user("What plan am I on?"),
        assistant_call("a", "get_subscription", {"customer_id": "cus_42"}),
        tool_result(
            "a", {"status": "error", "error": {"code": "UPSTREAM", "message": "billing is down"}}
        ),
    ]

    events = await run(request(messages, context=VERIFIED))

    text = text_of(events)
    assert calls_of(events) == []
    assert "billing is down" in text
    assert "try again" in text
    assert "human" in text


async def test_policy_question_quotes_passages_with_citation_markers() -> None:
    context = (
        "<retrieved>\n"
        "[1] Refund policy\n"
        "Duplicate charges are refunded in full within 5 business days.\n"
        "[2] Trials\n"
        "Trials last 14 days and can be extended once.\n"
        "</retrieved>"
    )

    events = await run(
        request([user("How long do refunds for duplicate charges take?")], context=context)
    )

    text = text_of(events)
    assert "refunded in full within 5 business days. [1]" in text
    assert "[2]" not in text


async def test_unknown_input_still_gets_an_answer() -> None:
    events = await run(request([user("zzz")], tools=[]))

    assert text_of(events)
    assert end_of(events).stop_reason == "end_turn"


async def test_tools_that_are_not_offered_are_never_called() -> None:
    events = await run(request([user("my email is ada@example.com")], tools=[]))

    assert calls_of(events) == []


async def test_custom_rules_replace_the_defaults() -> None:
    def echo(view) -> MockReply | None:
        return MockReply(tool_calls=(MockToolCall("search_tier_docs", {"query": view.user_text}),))

    provider = MockProvider(delay_ms=0, rules=[echo])

    events = await run(request([user("anything")]), provider)

    assert calls_of(events) == [("search_tier_docs", {"query": "anything"})]


# ------------------------------------------------------------------ structured calls

SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["billing", "technical"]},
        "confidence": {"type": "number", "minimum": 0.5},
        "tags": {"type": "array", "items": {"type": "string"}},
        "urgent": {"type": "boolean"},
    },
    "required": ["category", "confidence"],
}


async def structured_value(req: LLMRequest, provider: MockProvider | None = None) -> Any:
    return json.loads(text_of(await run(req, provider)))


async def test_default_structured_answer_satisfies_the_schema() -> None:
    # A purpose nobody registers: the agent registers "intent" process-wide when it is wired.
    req = request([user("hi")], tools=[], response_schema=SCHEMA, purpose="unregistered")

    value = await structured_value(req)

    assert value["category"] == "billing"
    assert value["confidence"] == 0.5
    assert value["tags"] == []
    assert value["urgent"] is False


async def test_default_structured_answer_resolves_refs_and_defaults() -> None:
    schema = {
        "type": "object",
        "properties": {
            "verdict": {"$ref": "#/$defs/Verdict"},
            "note": {"type": "string", "default": "fine"},
        },
        "$defs": {"Verdict": {"type": "string", "enum": ["pass", "fail"]}},
    }

    value = await structured_value(request([user("hi")], tools=[], response_schema=schema))

    assert value == {"verdict": "pass", "note": "fine"}


async def test_registered_responder_wins_for_its_purpose_only() -> None:
    registry = StructuredRegistry()
    registry.register("intent", lambda req: {"category": "technical", "confidence": 0.9})
    provider = MockProvider(delay_ms=0, structured=registry)

    custom = await structured_value(
        request([user("hi")], tools=[], response_schema=SCHEMA, purpose="intent"), provider
    )
    default = await structured_value(
        request([user("hi")], tools=[], response_schema=SCHEMA, purpose="verify"), provider
    )

    assert custom == {"category": "technical", "confidence": 0.9}
    assert default["category"] == "billing"


async def test_structured_calls_never_call_tools() -> None:
    events = await run(request([user("my email is ada@example.com")], response_schema=SCHEMA))

    assert calls_of(events) == []
    assert end_of(events).stop_reason == "end_turn"
