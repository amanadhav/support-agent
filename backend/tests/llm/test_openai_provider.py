"""OpenAICompatProvider against the real SDK over a replayed transport."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import openai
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
from app.llm.providers.base import AGENT_FALLBACK_ROLE, ModelMap
from app.llm.providers.openai_compat import (
    OpenAICompatProvider,
    strict_json_schema,
    to_openai_messages,
)

from .conftest import user_request
from .fakes import drain
from .http_fakes import (
    ReplayTransport,
    Reply,
    data_events,
    dropped_sse_response,
    json_response,
    sse_response,
)

MODEL = "gpt-5.6-terra"
VERIFY = ToolSpec(
    name="verify_identity",
    description="Verify a customer by email.",
    input_schema={"type": "object", "properties": {"email": {"type": "string"}}},
)
INTENT_SCHEMA = {
    "title": "Intent Result",
    "type": "object",
    "properties": {"category": {"type": "string"}, "note": {"type": "string", "default": ""}},
    "required": ["category"],
}

# --------------------------------------------------------------------------- recorded streams


def chunk(delta: dict[str, Any] | None = None, finish: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-01",
        "object": "chat.completion.chunk",
        "created": 1_780_000_000,
        "model": MODEL,
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        "usage": None,
    }


def text(*parts: str) -> list[dict[str, Any]]:
    return [chunk({"role": "assistant", "content": ""})] + [chunk({"content": p}) for p in parts]


def call_start(index: int, call_id: str | None, name: str, arguments: str = "") -> dict[str, Any]:
    call: dict[str, Any] = {
        "index": index,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }
    if call_id is not None:
        call["id"] = call_id
    return chunk({"tool_calls": [call]})


def call_args(index: int, arguments: str) -> dict[str, Any]:
    return chunk({"tool_calls": [{"index": index, "function": {"arguments": arguments}}]})


def usage_chunk(
    prompt: int = 120, completion: int = 30, details: dict | None = None
) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }
    if details is not None:
        usage["prompt_tokens_details"] = details
    return {
        "id": "chatcmpl-01",
        "object": "chat.completion.chunk",
        "created": 1_780_000_000,
        "model": MODEL,
        "choices": [],
        "usage": usage,
    }


def recorded(*parts: Any, finish: str | None = "stop", usage: dict | None = None):
    chunks: list[dict[str, Any]] = []
    for part in parts:
        chunks.extend(part if isinstance(part, list) else [part])
    if finish is not None:
        chunks.append(chunk(finish=finish))
    chunks.append(usage if usage is not None else usage_chunk())
    return sse_response(data_events(chunks))


def api_error(
    status: int, code: str | None = None, headers: dict[str, str] | None = None
) -> httpx2.Response:
    body = {"error": {"message": f"simulated {status}", "type": "error", "code": code}}
    return json_response(status, body, headers)


def provider_with(*replies: Reply, **options: Any) -> tuple[OpenAICompatProvider, ReplayTransport]:
    transport = ReplayTransport(replies)
    client = openai.AsyncOpenAI(
        api_key="test-key",
        max_retries=3,  # the adapter must switch SDK retries off on its own
        http_client=openai.DefaultAsyncHttpxClient(transport=transport),
    )
    models = ModelMap(agent=MODEL, fast="gpt-6-luna", agent_fallback="gpt-6-luna")
    return OpenAICompatProvider(models=models, client=client, **options), transport


# --------------------------------------------------------------------------- streaming


def test_implements_the_provider_protocol_and_maps_roles_to_models() -> None:
    provider, _ = provider_with()

    assert isinstance(provider, LLMProvider)
    assert provider.name == "openai"
    assert provider.model_for("agent") == MODEL
    assert provider.model_for("fast") == "gpt-6-luna"
    assert provider.model_for(AGENT_FALLBACK_ROLE) == "gpt-6-luna"


def test_base_url_is_honoured_for_compatible_endpoints() -> None:
    provider = OpenAICompatProvider(
        models=ModelMap(agent="llama-3.3-70b", fast="llama-3.1-8b"),
        api_key="placeholder",
        base_url="http://localhost:11434/v1",
    )

    assert provider.base_url.rstrip("/") == "http://localhost:11434/v1"


async def test_streams_text_and_assembles_tool_calls_by_index() -> None:
    provider, _ = provider_with(
        recorded(
            text("Let me ", "check."),
            call_start(0, "call_a", "verify_identity"),
            call_args(0, '{"email": "bob@'),
            call_start(1, "call_b", "get_subscription", '{"customer'),
            # Fragments of different calls may interleave: index is the only key.
            call_args(0, 'startup.example"}'),
            call_args(1, '_id": "cus_bob"}'),
            finish="tool_calls",
            usage=usage_chunk(
                prompt=5000,
                completion=64,
                details={"cached_tokens": 4096, "cache_write_tokens": 300},
            ),
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert [type(e) for e in events] == [
        TextDelta,
        TextDelta,
        ToolUseStart,
        ToolUseStart,
        ToolUseComplete,
        ToolUseComplete,
        MessageEnd,
    ]
    assert [(e.id, e.name) for e in events[2:4]] == [
        ("call_a", "verify_identity"),
        ("call_b", "get_subscription"),
    ]
    first = ToolUseBlock(
        id="call_a", name="verify_identity", input={"email": "bob@startup.example"}
    )
    second = ToolUseBlock(id="call_b", name="get_subscription", input={"customer_id": "cus_bob"})
    assert [e.block for e in events[4:6]] == [first, second]
    end = events[-1]
    assert end.stop_reason == "tool_use"
    assert end.content == [TextBlock(text="Let me check."), first, second]
    # 5000 prompt tokens split into uncached, cache read, and cache write.
    assert end.record.usage == Usage(
        input_tokens=604, output_tokens=64, cache_read_tokens=4096, cache_write_tokens=300
    )
    assert (end.record.provider, end.record.model) == ("openai", MODEL)


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("content_filter", "refusal"),
        ("something_new", "end_turn"),
    ],
)
async def test_finish_reasons_are_mapped(finish: str, expected: str) -> None:
    provider, _ = provider_with(recorded(text("Some text."), finish=finish))

    events = await drain(provider.stream(user_request(), model=MODEL))

    assert events[-1].stop_reason == expected
    assert events[-1].record.stop_reason == expected


@pytest.mark.parametrize("finish", ["tool_calls", "function_call", "stop", "length"])
async def test_complete_tool_calls_always_mean_tool_use(finish: str) -> None:
    provider, _ = provider_with(
        recorded(
            call_start(0, "call_a", "verify_identity", '{"email": "a@b.example"}'), finish=finish
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert events[-1].stop_reason == "tool_use"


async def test_usage_without_cache_details_or_without_any_usage() -> None:
    provider, _ = provider_with(
        recorded(text("a"), usage=usage_chunk(prompt=200, completion=9)),
        sse_response(data_events([*text("b"), chunk(finish="stop")])),
    )

    with_usage = await drain(provider.stream(user_request(), model=MODEL))
    without_usage = await drain(provider.stream(user_request(), model=MODEL))

    assert with_usage[-1].record.usage == Usage(input_tokens=200, output_tokens=9)
    assert without_usage[-1].record.usage == Usage()


async def test_closing_chunk_without_a_delta_is_tolerated() -> None:
    bare_finish = chunk(finish="stop")
    del bare_finish["choices"][0]["delta"]
    provider, _ = provider_with(sse_response(data_events([*text("Done."), bare_finish])))

    events = await drain(provider.stream(user_request(), model=MODEL))

    assert events[-1].stop_reason == "end_turn"
    assert events[-1].content == [TextBlock(text="Done.")]


async def test_tool_call_without_an_id_gets_a_generated_one() -> None:
    provider, _ = provider_with(
        recorded(call_start(0, None, "verify_identity", '{"email": "a@b.example"}'))
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    start, complete = events[0], events[1]
    assert start.id.startswith("call_")
    assert complete.block.id == start.id


async def test_calls_that_all_claim_index_zero_are_told_apart_by_id() -> None:
    provider, _ = provider_with(
        recorded(
            call_start(0, "call_a", "verify_identity", '{"email": "a@b.example"}'),
            call_start(0, "call_b", "get_subscription", '{"customer_id": "c1"}'),
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert [b.id for b in events[-1].content] == ["call_a", "call_b"]
    assert [b.input for b in events[-1].content] == [
        {"email": "a@b.example"},
        {"customer_id": "c1"},
    ]


# --------------------------------------------------------------------------- truncation, refusal


@pytest.mark.parametrize(
    "arguments", ['{"email": "bob@star', '"just a string"'], ids=["cut_off", "not_an_object"]
)
async def test_unusable_tool_arguments_raise_truncated(arguments: str) -> None:
    provider, _ = provider_with(
        recorded(call_start(0, "call_a", "verify_identity", arguments), finish="length")
    )

    events: list = []
    with pytest.raises(LLMError) as raised:
        async for event in provider.stream(user_request(tools=[VERIFY]), model=MODEL):
            events.append(event)

    assert raised.value.kind is LLMErrorKind.TRUNCATED
    assert (raised.value.provider, raised.value.model) == ("openai", MODEL)
    assert [type(e) for e in events] == [ToolUseStart]


async def test_refusal_text_becomes_a_refusal_stop_reason() -> None:
    provider, _ = provider_with(
        recorded(chunk({"refusal": "I cannot "}), chunk({"refusal": "help with that."}))
    )

    events = await drain(provider.stream(user_request(), model=MODEL))

    assert [type(e) for e in events] == [MessageEnd]
    assert events[0].stop_reason == "refusal"
    assert events[0].content == [TextBlock(text="I cannot help with that.")]


async def test_tool_calls_of_a_filtered_turn_are_not_handed_out() -> None:
    provider, _ = provider_with(
        recorded(
            text("Looking"),
            call_start(0, "call_a", "verify_identity", '{"email": "a@b'),
            finish="content_filter",
        )
    )

    events = await drain(provider.stream(user_request(tools=[VERIFY]), model=MODEL))

    assert events[-1].stop_reason == "refusal"
    assert events[-1].content == [TextBlock(text="Looking")]


# --------------------------------------------------------------------------- request shape


async def test_openai_dialect_request_shape() -> None:
    provider, transport = provider_with(recorded(text("Hi.")))
    request = user_request(
        system="You are Nimbus Assist.",
        context="Customer: not verified",
        tools=[VERIFY],
        max_tokens=400,
        temperature=0.2,
    )

    await drain(provider.stream(request, model=MODEL))

    body = transport.body
    assert body["model"] == MODEL
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    # Stable prompt first, volatile context last, so the prefix cache keeps hitting.
    assert body["messages"] == [
        {"role": "system", "content": "You are Nimbus Assist."},
        {"role": "user", "content": "How do refunds work?"},
        {"role": "system", "content": "Customer: not verified"},
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "verify_identity",
                "description": "Verify a customer by email.",
                "parameters": VERIFY.input_schema,
            },
        }
    ]
    assert body["tool_choice"] == "auto"
    # Reasoning is off, so the cap is exactly what the caller asked for.
    assert body["max_completion_tokens"] == 400
    assert body["reasoning_effort"] == "none"
    assert "max_tokens" not in body and "temperature" not in body


@pytest.mark.parametrize(("effort", "sent"), [("low", "low"), (None, None)])
async def test_reasoning_adds_headroom_to_the_output_cap(effort, sent) -> None:
    provider, transport = provider_with(
        recorded(text("Hi.")), reasoning_effort=effort, reasoning_headroom_tokens=600
    )

    await drain(provider.stream(user_request(max_tokens=400), model=MODEL))

    assert transport.body["max_completion_tokens"] == 1000
    assert transport.body.get("reasoning_effort") == sent


async def test_compat_dialect_uses_classic_parameters() -> None:
    provider, transport = provider_with(recorded(text("Hi.")), dialect="compat")

    await drain(provider.stream(user_request(max_tokens=400, temperature=0.2), model=MODEL))

    body = transport.body
    assert (body["max_tokens"], body["temperature"]) == (400, 0.2)
    assert "max_completion_tokens" not in body and "reasoning_effort" not in body


@pytest.mark.parametrize(
    ("choice", "sent"), [("auto", "auto"), ("none", "none"), ("any", "required")]
)
async def test_tool_choice_mapping(choice: str, sent: str) -> None:
    provider, transport = provider_with(recorded(text("Hi.")))

    await drain(provider.stream(user_request(tools=[VERIFY], tool_choice=choice), model=MODEL))

    assert transport.body["tool_choice"] == sent


async def test_no_tools_means_no_tool_parameters() -> None:
    provider, transport = provider_with(recorded(text("Hi.")))

    await drain(provider.stream(user_request(), model=MODEL))

    assert "tools" not in transport.body and "tool_choice" not in transport.body


# --------------------------------------------------------------------------- message translation


def test_messages_translate_tool_calls_and_tool_results_both_ways() -> None:
    request = user_request(
        system="System prompt.",
        messages=[
            Message(role="user", content=[TextBlock(text="I was charged twice.")]),
            Message(
                role="assistant",
                content=[
                    OpaqueBlock(provider="anthropic", data={"type": "thinking", "signature": "s"}),
                    TextBlock(text="Let me look."),
                    ToolUseBlock(id="call_1", name="get_subscription", input={"customer_id": "c1"}),
                    ToolUseBlock(id="call_2", name="get_contract_status", input={}),
                ],
            ),
            Message(
                role="user",
                content=[
                    TextBlock(text="By the way, thanks."),
                    ToolResultBlock(tool_use_id="call_1", content='{"tier": "pro"}'),
                    ToolResultBlock(
                        tool_use_id="call_2", content='{"status": "error"}', is_error=True
                    ),
                ],
            ),
        ],
    )

    translated = to_openai_messages(request)

    assert translated == [
        {"role": "system", "content": "System prompt."},
        {"role": "user", "content": "I was charged twice."},
        {
            "role": "assistant",
            "content": "Let me look.",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "get_subscription", "arguments": '{"customer_id": "c1"}'},
                },
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "get_contract_status", "arguments": "{}"},
                },
            ],
        },
        # Tool results directly follow the assistant message, user text comes after them.
        {"role": "tool", "tool_call_id": "call_1", "content": '{"tier": "pro"}'},
        {"role": "tool", "tool_call_id": "call_2", "content": '{"status": "error"}'},
        {"role": "user", "content": "By the way, thanks."},
    ]


def test_assistant_messages_with_only_opaque_blocks_are_skipped() -> None:
    request = user_request(
        system="",
        messages=[
            Message(role="user", content=[TextBlock(text="Hello")]),
            Message(
                role="assistant",
                content=[OpaqueBlock(provider="anthropic", data={"type": "redacted_thinking"})],
            ),
            Message(role="assistant", content=[ToolUseBlock(id="call_1", name="lookup", input={})]),
        ],
    )

    translated = to_openai_messages(request)

    assert [m["role"] for m in translated] == ["user", "assistant"]
    assert translated[1]["content"] is None  # tool calls without text carry null content
    assert translated[1]["tool_calls"][0]["id"] == "call_1"


# --------------------------------------------------------------------------- structured output


async def test_response_schema_is_sent_as_strict_json_schema() -> None:
    provider, transport = provider_with(recorded(text('{"category": "chitchat", "note": ""}')))

    events = await drain(
        provider.stream(user_request(role="fast", response_schema=INTENT_SCHEMA), model=MODEL)
    )

    response_format = transport.body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == "Intent_Result"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["category", "note"]
    assert events[-1].content == [TextBlock(text='{"category": "chitchat", "note": ""}')]


async def test_rejected_json_schema_falls_back_to_json_object_plus_prompt() -> None:
    provider, transport = provider_with(
        api_error(400),
        recorded(text('{"category": "chitchat"}')),
        recorded(text('{"category": "policy_question"}')),
    )
    request = user_request(system="Classify.", role="fast", response_schema=INTENT_SCHEMA)

    first = await drain(provider.stream(request, model=MODEL))
    second = await drain(provider.stream(request, model=MODEL))

    rejected, fallback, remembered = transport.bodies
    assert rejected["response_format"]["type"] == "json_schema"
    assert fallback["response_format"] == {"type": "json_object"}
    system = fallback["messages"][0]["content"]
    assert system.startswith("Classify.\n\n")
    assert "single JSON object" in system
    assert json.dumps(INTENT_SCHEMA, sort_keys=True) in system
    assert first[-1].content == [TextBlock(text='{"category": "chitchat"}')]
    # The model is remembered: the next call skips the rejected format.
    assert remembered["response_format"] == {"type": "json_object"}
    assert second[-1].content == [TextBlock(text='{"category": "policy_question"}')]


async def test_rejection_of_both_formats_is_a_bad_request_and_is_not_remembered() -> None:
    provider, transport = provider_with(api_error(400), api_error(422), recorded(text("{}")))
    request = user_request(role="fast", response_schema=INTENT_SCHEMA)

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(request, model=MODEL))
    await drain(provider.stream(request, model=MODEL))

    assert raised.value.kind is LLMErrorKind.BAD_REQUEST
    # The 400 may have had another cause, so json_schema is tried again next time.
    assert transport.bodies[2]["response_format"]["type"] == "json_schema"


async def test_bad_request_without_a_schema_is_not_resent() -> None:
    provider, transport = provider_with(api_error(400))

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(user_request(), model=MODEL))

    assert raised.value.kind is LLMErrorKind.BAD_REQUEST
    assert len(transport.requests) == 1


def test_strict_json_schema_closes_objects_and_requires_every_property() -> None:
    schema = {
        "type": "object",
        "properties": {
            "category": {"type": "string"},
            "tier": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            "customer": {"$ref": "#/$defs/Customer", "description": "Who is asking"},
            "tags": {"type": "array", "items": {"$ref": "#/$defs/Tag"}},
        },
        "required": ["category"],
        "$defs": {
            "Customer": {"type": "object", "properties": {"name": {"type": "string"}}},
            "Tag": {"type": "object", "properties": {"label": {"type": "string"}}},
        },
    }
    untouched = json.loads(json.dumps(schema))

    strict = strict_json_schema(schema)

    assert schema == untouched  # the caller's schema is not modified
    assert strict["additionalProperties"] is False
    assert strict["required"] == ["category", "tier", "customer", "tags"]
    assert "default" not in strict["properties"]["tier"]
    # A $ref with siblings is inlined, because strict mode does not allow the combination.
    customer = strict["properties"]["customer"]
    assert "$ref" not in customer
    assert customer["description"] == "Who is asking"
    assert customer["required"] == ["name"] and customer["additionalProperties"] is False
    # A bare $ref stays, and its definition is made strict in place.
    assert strict["properties"]["tags"]["items"] == {"$ref": "#/$defs/Tag"}
    assert strict["$defs"]["Tag"]["additionalProperties"] is False
    assert strict["$defs"]["Tag"]["required"] == ["label"]


# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("reply", "kind", "retry_after_s"),
    [
        (api_error(429, headers={"retry-after": "3"}), LLMErrorKind.RATE_LIMIT, 3.0),
        (api_error(429, headers={"retry-after-ms": "250"}), LLMErrorKind.RATE_LIMIT, 0.25),
        (api_error(429, code="insufficient_quota"), LLMErrorKind.AUTH, None),
        (api_error(401), LLMErrorKind.AUTH, None),
        (api_error(403), LLMErrorKind.AUTH, None),
        (api_error(402), LLMErrorKind.AUTH, None),
        (api_error(400), LLMErrorKind.BAD_REQUEST, None),
        (api_error(404, code="model_not_found"), LLMErrorKind.BAD_REQUEST, None),
        (api_error(422), LLMErrorKind.BAD_REQUEST, None),
        (api_error(500), LLMErrorKind.SERVER_ERROR, None),
        (api_error(502), LLMErrorKind.SERVER_ERROR, None),
        (api_error(503), LLMErrorKind.OVERLOADED, None),
        (api_error(504), LLMErrorKind.TIMEOUT, None),
        (api_error(408), LLMErrorKind.TIMEOUT, None),
        (httpx2.ConnectError("connection refused"), LLMErrorKind.CONNECTION, None),
        (httpx2.ReadTimeout("read timed out"), LLMErrorKind.TIMEOUT, None),
    ],
    ids=[
        "429_retry_after",
        "429_retry_after_ms",
        "429_quota",
        "401",
        "403",
        "402",
        "400",
        "404",
        "422",
        "500",
        "502",
        "503",
        "504",
        "408",
        "connection_refused",
        "read_timeout",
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
    assert (error.provider, error.model) == ("openai", MODEL)
    assert error.message
    assert len(transport.requests) == 1  # the client was built with max_retries=3


async def test_error_payload_in_the_middle_of_a_stream_is_a_server_error() -> None:
    body = data_events(
        [*text("The refund window is"), {"error": {"message": "upstream failed", "type": "x"}}],
        done=False,
    )
    provider, _ = provider_with(sse_response(body))

    seen: list = []
    with pytest.raises(LLMError) as raised:
        async for event in provider.stream(user_request(), model=MODEL):
            seen.append(event)

    assert raised.value.kind is LLMErrorKind.SERVER_ERROR
    assert "upstream failed" in raised.value.message
    assert [e.text for e in seen] == ["The refund window is"]


async def test_connection_dropped_mid_stream_is_a_connection_error() -> None:
    provider, _ = provider_with(dropped_sse_response(data_events(text("Partial"), done=False)))

    seen: list = []
    with pytest.raises(LLMError) as raised:
        async for event in provider.stream(user_request(), model=MODEL):
            seen.append(event)

    assert raised.value.kind is LLMErrorKind.CONNECTION
    assert [e.text for e in seen] == ["Partial"]


async def test_stream_that_ends_without_a_finish_reason_is_a_connection_error() -> None:
    provider, _ = provider_with(sse_response(data_events(text("Half an ans"))))

    with pytest.raises(LLMError) as raised:
        await drain(provider.stream(user_request(), model=MODEL))

    assert raised.value.kind is LLMErrorKind.CONNECTION
