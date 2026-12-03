"""AnthropicProvider against the real SDK over a replayed transport."""

from __future__ import annotations

from typing import Any

import anthropic
import httpx2
import pytest

from app.contracts.domain import (
    Message,
    OpaqueBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)
from app.contracts.interfaces import LLMProvider
from app.contracts.llm import (
    LLMError,
    LLMErrorKind,
    MessageEnd,
    TextDelta,
    ToolSpec,
    ToolUseComplete,
    ToolUseStart,
)
from app.llm.providers.anthropic_provider import AnthropicProvider, to_anthropic_messages
from app.llm.providers.base import AGENT_FALLBACK_ROLE, ModelMap

from .conftest import user_request
from .fakes import drain
from .http_fakes import (
    ReplayTransport,
    Reply,
    dropped_sse_response,
    json_response,
    named_events,
    sse_response,
)

MODEL = "claude-sonnet-5-5"
VERIFY = ToolSpec(
    name="verify_identity",
    description="Verify a customer by email.",
    input_schema={"type": "object", "properties": {"email": {"type": "string"}}},
)

# --------------------------------------------------------------------------- recorded streams


def message_start(**usage: int) -> dict[str, Any]:
    counts = {
        "input_tokens": 25,
        "output_tokens": 1,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    counts.update(usage)
    return {
        "type": "message_start",
        "message": {
            "id": "msg_01",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": counts,
        },
    }


def text_block(index: int, *chunks: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "text", "text": ""},
        },
        *(
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "text_delta", "text": chunk},
            }
            for chunk in chunks
        ),
        {"type": "content_block_stop", "index": index},
    ]


def tool_block(index: int, call_id: str, name: str, *fragments: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}},
        },
        *(
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "input_json_delta", "partial_json": fragment},
            }
            for fragment in fragments
        ),
        {"type": "content_block_stop", "index": index},
    ]


def thinking_block(index: int, signature: str = "sig-abc") -> list[dict[str, Any]]:
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        {
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "signature_delta", "signature": signature},
        },
        {"type": "content_block_stop", "index": index},
    ]


def message_end(stop_reason: str = "end_turn", output_tokens: int = 42) -> list[dict[str, Any]]:
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": output_tokens},
        },
        {"type": "message_stop"},
    ]


def recorded(*parts: Any, **usage: int) -> httpx2.Response:
    events: list[dict[str, Any]] = [message_start(**usage)]
    for part in parts:
        events.extend(part if isinstance(part, list) else [part])
    return sse_response(named_events(events))


def api_error(
    status: int,
    error_type: str,
    *,
    headers: dict[str, str] | None = None,
    details: dict | None = None,
):
    error: dict[str, Any] = {"type": error_type, "message": f"simulated {error_type}"}
    if details:
        error["details"] = details
    return json_response(status, {"type": "error", "error": error}, headers)


def provider_with(*replies: Reply, **options: Any) -> tuple[AnthropicProvider, ReplayTransport]:
    transport = ReplayTransport(replies)
    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=3,  # the adapter must switch SDK retries off on its own
        http_client=anthropic.DefaultAsyncHttpxClient(transport=transport),
    )
    models = ModelMap(agent=MODEL, fast="claude-haiku-5-5", agent_fallback="claude-haiku-5-5")
    return AnthropicProvider(models=models, client=client, **options), transport


# --------------------------------------------------------------------------- streaming


def test_implements_the_provider_protocol_and_maps_roles_to_models() -> None:
    provider, _ = provider_with()

    assert isinstance(provider, LLMProvider)
    assert provider.name == "anthropic"
    assert provider.model_for("agent") == MODEL
    assert provider.model_for("fast") == "claude-haiku-5-5"
    assert provider.model_for(AGENT_FALLBACK_ROLE) == "claude-haiku-5-5"


async def test_streams_text_then_tool_events_then_one_final_message() -> None:
    provider, _ = provider_with(
        recorded(
            thinking_block(0),
            text_block(1, "Let me ", "check that."),
            tool_block(2, "toolu_01", "verify_identity", '{"email": "bob@', 'startup.example"}'),
            message_end("tool_use", output_tokens=58),
            input_tokens=310,
            cache_read_input_tokens=4200,
            cache_creation_input_tokens=120,
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert [type(e) for e in events] == [
        TextDelta,
        TextDelta,
        ToolUseStart,
        ToolUseComplete,
        MessageEnd,
    ]
    assert [e.text for e in events[:2]] == ["Let me ", "check that."]
    assert (events[2].id, events[2].name) == ("toolu_01", "verify_identity")
    call = ToolUseBlock(
        id="toolu_01", name="verify_identity", input={"email": "bob@startup.example"}
    )
    assert events[3].block == call
    end = events[4]
    assert end.stop_reason == "tool_use"
    # Reasoning is kept verbatim as an opaque block so it can be replayed to Anthropic.
    assert end.content == [
        OpaqueBlock(
            provider="anthropic",
            data={"type": "thinking", "thinking": "", "signature": "sig-abc"},
        ),
        TextBlock(text="Let me check that."),
        call,
    ]
    assert end.record.usage == Usage(
        input_tokens=310, output_tokens=58, cache_read_tokens=4200, cache_write_tokens=120
    )
    assert (end.record.provider, end.record.model, end.record.purpose) == (
        "anthropic",
        MODEL,
        "agent",
    )
    assert end.record.stop_reason == "tool_use"


async def test_tool_start_is_emitted_before_its_input_has_finished_streaming() -> None:
    provider, _ = provider_with(
        recorded(
            tool_block(0, "toolu_a", "verify_identity", '{"email": "a@b.example"}'),
            tool_block(1, "toolu_b", "verify_identity", ""),
            message_end("tool_use"),
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert [type(e) for e in events] == [
        ToolUseStart,
        ToolUseComplete,
        ToolUseStart,
        ToolUseComplete,
        MessageEnd,
    ]
    # A tool call without arguments streams no JSON at all and means an empty object.
    assert events[3].block.input == {}
    assert [b.id for b in events[4].content] == ["toolu_a", "toolu_b"]


@pytest.mark.parametrize(
    ("api_reason", "expected"),
    [
        ("end_turn", "end_turn"),
        ("max_tokens", "max_tokens"),
        ("stop_sequence", "stop_sequence"),
        ("refusal", "refusal"),
        ("model_context_window_exceeded", "max_tokens"),
        ("pause_turn", "end_turn"),
    ],
)
async def test_stop_reasons_are_mapped(api_reason: str, expected: str) -> None:
    provider, _ = provider_with(recorded(text_block(0, "Some text."), message_end(api_reason)))

    events = await drain(provider.stream(user_request(), model=MODEL))

    assert events[-1].stop_reason == expected
    assert events[-1].record.stop_reason == expected


async def test_token_limit_right_after_a_complete_tool_call_still_means_tool_use() -> None:
    provider, _ = provider_with(
        recorded(
            tool_block(0, "toolu_01", "verify_identity", '{"email": "a@b.example"}'),
            message_end("max_tokens"),
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert events[-1].stop_reason == "tool_use"


# --------------------------------------------------------------------------- truncation


@pytest.mark.parametrize(
    "fragments",
    [('{"email": "bob@star',), ('["not", "an", "object"]',)],
    ids=["cut_off", "not_an_object"],
)
async def test_unusable_tool_input_raises_truncated(fragments: tuple[str, ...]) -> None:
    provider, _ = provider_with(
        recorded(
            text_block(0, "One moment."),
            tool_block(1, "toolu_01", "verify_identity", *fragments),
            message_end("max_tokens"),
        )
    )

    events: list = []
    with pytest.raises(LLMError) as raised:
        async for event in provider.stream(user_request(tools=[VERIFY]), model=MODEL):
            events.append(event)

    assert raised.value.kind is LLMErrorKind.TRUNCATED
    assert (raised.value.provider, raised.value.model) == ("anthropic", MODEL)
    # The call was announced but never completed, and no final message was produced.
    assert [type(e) for e in events] == [TextDelta, ToolUseStart]


async def test_tool_input_the_sdk_cannot_parse_at_all_raises_truncated() -> None:
    provider, _ = provider_with(
        recorded(
            tool_block(0, "toolu_01", "verify_identity", '{"email": bob}'),
            message_end("tool_use"),
        )
    )

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert raised.value.kind is LLMErrorKind.TRUNCATED


async def test_refusal_that_cuts_a_tool_call_off_is_a_refusal_without_tool_blocks() -> None:
    provider, _ = provider_with(
        recorded(
            text_block(0, "I will look"),
            tool_block(1, "toolu_01", "verify_identity", '{"email": "bo'),
            message_end("refusal"),
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert end.stop_reason == "refusal"
    assert end.content == [TextBlock(text="I will look")]
    assert not any(isinstance(e, ToolUseComplete) for e in events)


async def test_complete_tool_calls_of_a_refused_turn_are_not_handed_out() -> None:
    provider, _ = provider_with(
        recorded(
            tool_block(0, "toolu_01", "verify_identity", '{"email": "a@b.example"}'),
            message_end("refusal"),
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert events[-1].stop_reason == "refusal"
    assert events[-1].content == []


# --------------------------------------------------------------------------- request shape


async def test_system_prompt_is_cached_and_context_follows_the_breakpoint() -> None:
    provider, transport = provider_with(recorded(text_block(0, "Hi."), message_end()))
    request = user_request(
        system="You are Nimbus Assist.", context="Customer: not verified\n[1] Refunds ..."
    )

    await drain(provider.stream(request, model=MODEL))

    body = transport.body
    assert body["system"] == [
        {
            "type": "text",
            "text": "You are Nimbus Assist.",
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": "Customer: not verified\n[1] Refunds ..."},
    ]
    assert body["model"] == MODEL
    assert body["stream"] is True
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "How do refunds work?"}]}
    ]
    assert "tools" not in body and "tool_choice" not in body


async def test_without_context_only_the_cached_system_block_is_sent() -> None:
    provider, transport = provider_with(recorded(text_block(0, "Hi."), message_end()))

    await drain(provider.stream(user_request(), model=MODEL))

    assert [block.get("cache_control") for block in transport.body["system"]] == [
        {"type": "ephemeral"}
    ]


async def test_tools_are_sent_with_schema_and_eager_input_streaming() -> None:
    provider, transport = provider_with(recorded(text_block(0, "Hi."), message_end()))

    await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert transport.body["tools"] == [
        {
            "name": "verify_identity",
            "description": "Verify a customer by email.",
            "input_schema": VERIFY.input_schema,
            "eager_input_streaming": True,
        }
    ]
    assert transport.body["tool_choice"] == {"type": "auto"}


async def test_tool_choice_none_is_passed_through() -> None:
    provider, transport = provider_with(recorded(text_block(0, "Hi."), message_end()))

    await drain(provider.stream(user_request(tools=[VERIFY], tool_choice="none"), model=MODEL))

    assert transport.body["tool_choice"] == {"type": "none"}


async def test_forced_tool_choice_is_sent_to_models_that_accept_it() -> None:
    provider, transport = provider_with(recorded(text_block(0, "Hi."), message_end()))
    request = user_request(tools=[VERIFY], tool_choice="any")

    await drain(provider.stream(request, model="claude-haiku-5-5"))

    assert transport.body["tool_choice"] == {"type": "any"}
    assert len(transport.body["system"]) == 1


async def test_forced_tool_choice_becomes_a_prompt_instruction_elsewhere() -> None:
    provider, transport = provider_with(recorded(text_block(0, "Hi."), message_end()))
    request = user_request(tools=[VERIFY], tool_choice="any", context="Customer: Bob")

    await drain(provider.stream(request, model=MODEL))

    body = transport.body
    assert body["tool_choice"] == {"type": "auto"}
    volatile = body["system"][1]
    assert volatile["text"].startswith("Customer: Bob\n\n")
    assert "Call one of the available tools" in volatile["text"]
    assert "cache_control" not in volatile  # the instruction must not disturb the cached prefix


async def test_max_tokens_gets_headroom_and_effort_follows_the_role() -> None:
    provider, transport = provider_with(
        recorded(text_block(0, "a"), message_end()),
        recorded(text_block(0, "b"), message_end()),
        agent_effort="medium",
        fast_effort="low",
        reasoning_headroom_tokens=500,
    )

    await drain(provider.stream(user_request(max_tokens=300), model=MODEL))
    await drain(provider.stream(user_request(role="fast"), model="claude-haiku-5-5"))

    agent_body, fast_body = transport.bodies
    assert agent_body["max_tokens"] == 800
    assert agent_body["output_config"] == {"effort": "medium"}
    assert fast_body["max_tokens"] == 1524
    assert fast_body["output_config"] == {"effort": "low"}


async def test_no_effort_configured_and_no_sampling_parameters_are_sent() -> None:
    provider, transport = provider_with(
        recorded(text_block(0, "a"), message_end()), agent_effort=None
    )

    await drain(provider.stream(user_request(temperature=0.2), model=MODEL))

    assert "output_config" not in transport.body
    assert "temperature" not in transport.body  # rejected by the current Messages API


async def test_response_schema_uses_native_structured_outputs() -> None:
    provider, transport = provider_with(
        recorded(text_block(0, '{"category": "policy_question"}'), message_end())
    )
    schema = {
        "type": "object",
        "properties": {"category": {"type": "string", "enum": ["policy_question", "chitchat"]}},
        "required": ["category"],
    }

    events = await drain(
        provider.stream(user_request(role="fast", response_schema=schema), model=MODEL)
    )

    output_format = transport.body["output_config"]["format"]
    assert output_format["type"] == "json_schema"
    assert output_format["schema"]["additionalProperties"] is False
    assert output_format["schema"]["required"] == ["category"]
    assert output_format["schema"]["properties"]["category"]["enum"] == [
        "policy_question",
        "chitchat",
    ]
    assert events[-1].content == [TextBlock(text='{"category": "policy_question"}')]


async def test_schema_the_api_cannot_express_is_a_bad_request() -> None:
    provider, transport = provider_with()

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(user_request(response_schema={"title": "x"}), model=MODEL))

    assert raised.value.kind is LLMErrorKind.BAD_REQUEST
    assert transport.requests == []


# --------------------------------------------------------------------------- message translation


def reasoning(signature: str, provider: str = "anthropic") -> OpaqueBlock:
    return OpaqueBlock(
        provider=provider, data={"type": "thinking", "thinking": "", "signature": signature}
    )


def test_messages_translate_text_tool_calls_and_tool_results() -> None:
    messages = [
        Message(role="user", content=[TextBlock(text="I was charged twice.")]),
        Message(
            role="assistant",
            content=[
                TextBlock(text="Let me look."),
                ToolUseBlock(id="toolu_1", name="get_subscription", input={"customer_id": "c1"}),
            ],
        ),
        Message(
            role="user",
            content=[
                TextBlock(text="Also, my email changed."),
                ToolResultBlock(
                    tool_use_id="toolu_1", content='{"status": "error"}', is_error=True
                ),
                ToolResultBlock(tool_use_id="toolu_2", content=""),
            ],
        ),
    ]

    translated, replayed = to_anthropic_messages(messages)

    assert replayed is False
    assert translated == [
        {"role": "user", "content": [{"type": "text", "text": "I was charged twice."}]},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Let me look."},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "get_subscription",
                    "input": {"customer_id": "c1"},
                },
            ],
        },
        {
            "role": "user",
            "content": [
                # Tool results lead the message, text follows them.
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": '{"status": "error"}',
                    "is_error": True,
                },
                {"type": "tool_result", "tool_use_id": "toolu_2"},
                {"type": "text", "text": "Also, my email changed."},
            ],
        },
    ]


def test_empty_text_blocks_and_messages_left_empty_are_dropped() -> None:
    messages = [
        Message(role="user", content=[TextBlock(text="Hello")]),
        Message(role="assistant", content=[TextBlock(text="  ")]),
        Message(role="user", content=[TextBlock(text=""), TextBlock(text="Still there?")]),
    ]

    translated, _ = to_anthropic_messages(messages)

    assert translated == [
        {"role": "user", "content": [{"type": "text", "text": "Hello"}]},
        {"role": "user", "content": [{"type": "text", "text": "Still there?"}]},
    ]


def test_reasoning_is_replayed_only_inside_the_current_tool_loop() -> None:
    messages = [
        Message(role="user", content=[TextBlock(text="First question")]),
        Message(role="assistant", content=[reasoning("old-turn"), TextBlock(text="An answer.")]),
        Message(role="user", content=[TextBlock(text="Second question")]),
        Message(
            role="assistant",
            content=[
                reasoning("this-turn"),
                ToolUseBlock(id="toolu_9", name="get_subscription", input={}),
            ],
        ),
        Message(role="user", content=[ToolResultBlock(tool_use_id="toolu_9", content="{}")]),
    ]

    translated, replayed = to_anthropic_messages(messages)

    assert replayed is True
    # The earlier turn was produced under a different context block: its reasoning is gone.
    assert translated[1]["content"] == [{"type": "text", "text": "An answer."}]
    # The current tool loop keeps its reasoning, verbatim and in its original position.
    assert translated[3]["content"] == [
        {"type": "thinking", "thinking": "", "signature": "this-turn"},
        {"type": "tool_use", "id": "toolu_9", "name": "get_subscription", "input": {}},
    ]


def test_reasoning_from_other_providers_is_always_dropped() -> None:
    messages = [
        Message(role="user", content=[TextBlock(text="Question")]),
        Message(
            role="assistant",
            content=[
                reasoning("foreign", provider="openai"),
                ToolUseBlock(id="t1", name="get_subscription", input={}),
            ],
        ),
        Message(role="user", content=[ToolResultBlock(tool_use_id="t1", content="{}")]),
    ]

    translated, replayed = to_anthropic_messages(messages)

    assert replayed is False
    assert [block["type"] for block in translated[1]["content"]] == ["tool_use"]


def test_nothing_is_replayed_when_the_turn_start_is_outside_the_window() -> None:
    messages = [
        Message(
            role="assistant",
            content=[reasoning("orphan"), ToolUseBlock(id="t1", name="get_subscription", input={})],
        ),
        Message(role="user", content=[ToolResultBlock(tool_use_id="t1", content="{}")]),
    ]

    translated, replayed = to_anthropic_messages(messages)

    assert replayed is False
    assert [block["type"] for block in translated[0]["content"]] == ["tool_use"]


def tool_loop_request():
    return user_request(
        tools=[VERIFY],
        messages=[
            Message(role="user", content=[TextBlock(text="Check bob@startup.example")]),
            Message(
                role="assistant",
                content=[
                    reasoning("sig-live"),
                    ToolUseBlock(id="toolu_1", name="verify_identity", input={"email": "b@s.e"}),
                ],
            ),
            Message(
                role="user",
                content=[ToolResultBlock(tool_use_id="toolu_1", content='{"status": "ok"}')],
            ),
        ],
    )


async def test_request_rejected_with_replayed_reasoning_is_resent_without_it() -> None:
    provider, transport = provider_with(
        api_error(400, "invalid_request_error"),
        recorded(text_block(0, "You are verified."), message_end()),
    )

    events = await drain(provider.stream(tool_loop_request(), model=MODEL))

    first, second = transport.bodies
    assert [b["type"] for b in first["messages"][1]["content"]] == ["thinking", "tool_use"]
    assert [b["type"] for b in second["messages"][1]["content"]] == ["tool_use"]
    assert events[-1].content == [TextBlock(text="You are verified.")]


async def test_bad_request_without_replayed_reasoning_is_not_resent() -> None:
    provider, transport = provider_with(api_error(400, "invalid_request_error"))

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(user_request(), model=MODEL))

    assert raised.value.kind is LLMErrorKind.BAD_REQUEST
    assert len(transport.requests) == 1


async def test_second_rejection_after_stripping_reasoning_is_a_bad_request() -> None:
    provider, transport = provider_with(
        api_error(400, "invalid_request_error"), api_error(400, "invalid_request_error")
    )

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(tool_loop_request(), model=MODEL))

    assert raised.value.kind is LLMErrorKind.BAD_REQUEST
    assert len(transport.requests) == 2


# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("reply", "kind", "retry_after_s"),
    [
        (
            api_error(429, "rate_limit_error", headers={"retry-after": "7"}),
            LLMErrorKind.RATE_LIMIT,
            7.0,
        ),
        (
            api_error(429, "rate_limit_error", headers={"retry-after-ms": "1500"}),
            LLMErrorKind.RATE_LIMIT,
            1.5,
        ),
        (api_error(429, "rate_limit_error"), LLMErrorKind.RATE_LIMIT, None),
        (
            api_error(
                429, "rate_limit_error", details={"error_code": "enforced_spend_limit_reached"}
            ),
            LLMErrorKind.AUTH,
            None,
        ),
        (api_error(529, "overloaded_error"), LLMErrorKind.OVERLOADED, None),
        (api_error(500, "api_error"), LLMErrorKind.SERVER_ERROR, None),
        (api_error(503, "api_error"), LLMErrorKind.SERVER_ERROR, None),
        (api_error(504, "timeout_error"), LLMErrorKind.TIMEOUT, None),
        (api_error(408, "timeout_error"), LLMErrorKind.TIMEOUT, None),
        (api_error(401, "authentication_error"), LLMErrorKind.AUTH, None),
        (api_error(403, "permission_error"), LLMErrorKind.AUTH, None),
        (api_error(402, "billing_error"), LLMErrorKind.AUTH, None),
        (api_error(400, "invalid_request_error"), LLMErrorKind.BAD_REQUEST, None),
        (api_error(404, "not_found_error"), LLMErrorKind.BAD_REQUEST, None),
        (api_error(413, "request_too_large"), LLMErrorKind.BAD_REQUEST, None),
        (httpx2.ConnectError("connection refused"), LLMErrorKind.CONNECTION, None),
        (httpx2.ReadTimeout("read timed out"), LLMErrorKind.TIMEOUT, None),
        (httpx2.ConnectTimeout("connect timed out"), LLMErrorKind.TIMEOUT, None),
    ],
    ids=[
        "429_retry_after",
        "429_retry_after_ms",
        "429_plain",
        "429_spend_cap",
        "529_overloaded",
        "500",
        "503",
        "504",
        "408",
        "401",
        "403",
        "402",
        "400",
        "404",
        "413",
        "connection_refused",
        "read_timeout",
        "connect_timeout",
    ],
)
async def test_errors_are_mapped_and_never_retried_by_the_sdk(
    reply: Reply, kind: LLMErrorKind, retry_after_s: float | None
) -> None:
    provider, transport = provider_with(reply)

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(user_request(), model=MODEL))

    error = raised.value
    assert error.kind is kind
    assert error.retry_after_s == retry_after_s
    assert (error.provider, error.model) == ("anthropic", MODEL)
    assert error.message
    assert len(transport.requests) == 1  # the client was built with max_retries=3
    assert transport.requests[0].headers["x-stainless-retry-count"] == "0"


@pytest.mark.parametrize(
    ("error_type", "kind"),
    [
        ("overloaded_error", LLMErrorKind.OVERLOADED),
        ("api_error", LLMErrorKind.SERVER_ERROR),
        ("rate_limit_error", LLMErrorKind.RATE_LIMIT),
        ("some_future_error", LLMErrorKind.SERVER_ERROR),
    ],
)
async def test_error_event_in_the_middle_of_a_stream_is_classified_by_its_type(
    error_type: str, kind: LLMErrorKind
) -> None:
    events = [
        message_start(),
        *text_block(0, "The refund window is")[:2],
        {"type": "error", "error": {"type": error_type, "message": "mid-stream failure"}},
    ]
    provider, _ = provider_with(sse_response(named_events(events)))

    seen: list = []
    with pytest.raises(LLMError) as raised:
        async for event in provider.stream(user_request(), model=MODEL):
            seen.append(event)

    assert raised.value.kind is kind
    assert [e.text for e in seen] == ["The refund window is"]


async def test_connection_dropped_mid_stream_is_a_connection_error() -> None:
    head = named_events([message_start(), *text_block(0, "Partial ans")[:2]])
    provider, _ = provider_with(dropped_sse_response(head))

    seen: list = []
    with pytest.raises(LLMError) as raised:
        async for event in provider.stream(user_request(), model=MODEL):
            seen.append(event)

    assert raised.value.kind is LLMErrorKind.CONNECTION
    assert [e.text for e in seen] == ["Partial ans"]
