"""Anthropic Messages API adapter: async streaming, prompt caching, tools, structured output.

Request shape:

* The stable system prompt is the first system block and carries the cache breakpoint, so
  tools and system prompt are served from the prompt cache. The volatile per-turn context
  is a second system block after the breakpoint and never invalidates that prefix.
* Sampling parameters are not sent. The current Messages API rejects `temperature` on
  every model, so `LLMRequest.temperature` has no effect here.
* Thinking is left at the model default (adaptive) and steered with `output_config.effort`.
  Thinking tokens count against `max_tokens`, so a configurable headroom is added on top
  of what the caller asked for.

Reasoning blocks come back as `OpaqueBlock`s. They are bound to the exact prefix that
produced them (system, tools, and every earlier message), and both the per-turn context
and the history window change between turns. They are therefore replayed only inside the
current tool loop, where the prefix is stable and the model needs its own reasoning back.
If the API still rejects a request that replays them, it is sent once more without them.
That is a corrected request, not a retry: transient failures are left to the gateway.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx2

from app.contracts.domain import (
    ContentBlock,
    Message,
    OpaqueBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)
from app.contracts.llm import (
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMStreamEvent,
    MessageEnd,
    StopReason,
    TextDelta,
    ToolUseComplete,
    ToolUseStart,
)

from .base import ModelMap, draft_record, parse_tool_input, resolve_stop_reason, retry_after_seconds

PROVIDER_NAME = "anthropic"

# Models documented to accept a forced tool choice. Newer models answer 400 to it, so any
# model not listed here is steered through the prompt instead, which works everywhere.
_FORCED_TOOL_CHOICE_MODELS = frozenset(
    {
        "claude-haiku-5-5",
        "claude-haiku-4-5",
        "claude-sonnet-5",
        "claude-sonnet-4-6",
        "claude-opus-5",
        "claude-opus-4-8",
    }
)
_USE_A_TOOL = "Call one of the available tools in this reply. Do not answer in plain text."

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "stop_sequence": "stop_sequence",
    "refusal": "refusal",
    "pause_turn": "end_turn",  # server tools only, which this product does not use
}

# Mid-stream errors arrive on a 200 response, so only the body's error type classifies them.
_KIND_BY_ERROR_TYPE: dict[str, LLMErrorKind] = {
    "rate_limit_error": LLMErrorKind.RATE_LIMIT,
    "overloaded_error": LLMErrorKind.OVERLOADED,
    "api_error": LLMErrorKind.SERVER_ERROR,
    "timeout_error": LLMErrorKind.TIMEOUT,
    "authentication_error": LLMErrorKind.AUTH,
    "permission_error": LLMErrorKind.AUTH,
    "billing_error": LLMErrorKind.AUTH,
    "invalid_request_error": LLMErrorKind.BAD_REQUEST,
    "not_found_error": LLMErrorKind.BAD_REQUEST,
}
# A spend cap answers 429 but does not clear by waiting a few seconds. Treat it like a
# credential problem so the gateway moves to the next target instead of retrying.
_SPEND_CAP_CODES = frozenset({"enforced_spend_limit_reached", "contract_spend_limit_reached"})
_MAX_ERROR_CHARS = 300


@dataclass
class _PendingTool:
    """A tool call whose input is still streaming."""

    id: str
    name: str
    json: str = ""
    block: ToolUseBlock | None = None
    broken: bool = False


class AnthropicProvider:
    """`LLMProvider` over `anthropic.AsyncAnthropic`. SDK retries are disabled."""

    name = PROVIDER_NAME

    def __init__(
        self,
        *,
        models: ModelMap,
        api_key: str | None = None,
        client: anthropic.AsyncAnthropic | None = None,
        agent_effort: str | None = "low",
        fast_effort: str | None = "low",
        reasoning_headroom_tokens: int = 1024,
        request_timeout_s: float = 90.0,
        connect_timeout_s: float = 10.0,
    ) -> None:
        base = client or anthropic.AsyncAnthropic(
            api_key=api_key,
            timeout=anthropic.Timeout(request_timeout_s, connect=connect_timeout_s),
        )
        # The gateway owns retries and backoff. The SDK must not retry underneath it.
        self._client = base.with_options(max_retries=0)
        self._models = models
        self._agent_effort = agent_effort
        self._fast_effort = fast_effort
        self._headroom = reasoning_headroom_tokens

    def model_for(self, role: str) -> str:
        return self._models.for_role(role)

    async def stream(
        self, request: LLMRequest, *, model: str
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        messages, replayed_reasoning = to_anthropic_messages(request.messages)
        try:
            try:
                async for event in self._call(request, model, messages):
                    yield event
            except anthropic.BadRequestError:
                if not replayed_reasoning:
                    raise
                # A 400 arrives before any event. The most likely cause with reasoning in
                # the request is a block bound to a prefix that has since changed.
                messages, _ = to_anthropic_messages(request.messages, replay_reasoning=False)
                async for event in self._call(request, model, messages):
                    yield event
        except LLMError:
            raise
        except anthropic.APIError as exc:
            raise map_error(exc, model) from exc
        except httpx2.TimeoutException as exc:
            raise self._error(LLMErrorKind.TIMEOUT, f"stream timed out: {exc}", model) from exc
        except httpx2.TransportError as exc:
            raise self._error(
                LLMErrorKind.CONNECTION, f"stream interrupted: {type(exc).__name__}", model
            ) from exc

    async def _call(
        self, request: LLMRequest, model: str, messages: list[dict[str, Any]]
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """One streamed request. Raises SDK errors unmapped so `stream` can react to them."""
        params = self._params(request, model, messages)
        tools: dict[int, _PendingTool] = {}
        try:
            async with self._client.messages.stream(**params) as stream:
                async for event in stream:
                    if event.type == "content_block_start":
                        block = event.content_block
                        if block.type == "tool_use":
                            tools[event.index] = _PendingTool(id=block.id, name=block.name)
                            yield ToolUseStart(id=block.id, name=block.name)
                    elif event.type == "content_block_delta":
                        delta = event.delta
                        if delta.type == "text_delta":
                            if delta.text:
                                yield TextDelta(text=delta.text)
                        elif delta.type == "input_json_delta" and event.index in tools:
                            tools[event.index].json += delta.partial_json
                    elif event.type == "content_block_stop" and event.index in tools:
                        pending = tools[event.index]
                        parsed = parse_tool_input(pending.json)
                        if parsed is None:
                            pending.broken = True
                        else:
                            pending.block = ToolUseBlock(
                                id=pending.id, name=pending.name, input=parsed
                            )
                            yield ToolUseComplete(block=pending.block)
                message = await stream.get_final_message()
        except ValueError as exc:
            if type(exc) is not ValueError:
                raise  # a subclass such as a validation error is a bug, not model output
            # The SDK's own accumulator could not make sense of the streamed tool input.
            raise self._error(
                LLMErrorKind.TRUNCATED, "the model produced unparseable tool input", model
            ) from exc

        raw_reason = _STOP_REASONS.get(message.stop_reason or "end_turn", "end_turn")
        refused = raw_reason == "refusal"
        if not refused and any(tool.broken for tool in tools.values()):
            # A refusal can cut a tool call off mid-input, which is not a truncation.
            raise self._error(
                LLMErrorKind.TRUNCATED, "tool input JSON was cut off or malformed", model
            )
        content = _final_content(message.content, tools, refused=refused)
        stop_reason = resolve_stop_reason(
            raw_reason, has_tool_calls=any(isinstance(b, ToolUseBlock) for b in content)
        )
        usage = Usage(
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            cache_read_tokens=message.usage.cache_read_input_tokens or 0,
            cache_write_tokens=message.usage.cache_creation_input_tokens or 0,
        )
        yield MessageEnd(
            stop_reason=stop_reason,
            content=content,
            record=draft_record(
                provider=self.name,
                model=model,
                request=request,
                usage=usage,
                stop_reason=stop_reason,
            ),
        )

    def _params(
        self, request: LLMRequest, model: str, messages: list[dict[str, Any]]
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens + self._headroom,
            "messages": messages,
        }
        volatile = [request.context] if request.context else []
        if request.tools:
            params["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                    # Stream tool input as it is generated. The input is parsed strictly
                    # here and validated against its schema by the tool registry.
                    "eager_input_streaming": True,
                }
                for tool in request.tools
            ]
            if request.tool_choice == "any" and model not in _FORCED_TOOL_CHOICE_MODELS:
                params["tool_choice"] = {"type": "auto"}
                volatile.append(_USE_A_TOOL)
            else:
                params["tool_choice"] = {"type": request.tool_choice}

        system: list[dict[str, Any]] = []
        if request.system.strip():
            system.append(
                {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
            )
        if volatile:
            system.append({"type": "text", "text": "\n\n".join(volatile)})
        if system:
            params["system"] = system

        output_config: dict[str, Any] = {}
        effort = self._fast_effort if request.role == "fast" else self._agent_effort
        if effort:
            output_config["effort"] = effort
        if request.response_schema is not None:
            try:
                schema = anthropic.transform_schema(request.response_schema)
            except ValueError as exc:
                raise self._error(
                    LLMErrorKind.BAD_REQUEST, f"unsupported response schema: {exc}", model
                ) from exc
            output_config["format"] = {"type": "json_schema", "schema": schema}
        if output_config:
            params["output_config"] = output_config
        return params

    def _error(self, kind: LLMErrorKind, message: str, model: str) -> LLMError:
        return LLMError(kind, message, provider=self.name, model=model)


# ---------------------------------------------------------------------- translation


def to_anthropic_messages(
    messages: list[Message], *, replay_reasoning: bool = True
) -> tuple[list[dict[str, Any]], bool]:
    """Contract messages as Messages API params, and whether reasoning blocks were replayed.

    Opaque blocks from other providers are always dropped. Anthropic's own are kept only
    for assistant messages of the current tool loop (see the module docstring).
    """
    loop_start = _current_turn_start(messages) if replay_reasoning else len(messages)
    out: list[dict[str, Any]] = []
    replayed = False
    for index, message in enumerate(messages):
        results: list[dict[str, Any]] = []
        others: list[dict[str, Any]] = []
        for block in message.content:
            if isinstance(block, ToolResultBlock):
                result: dict[str, Any] = {"type": "tool_result", "tool_use_id": block.tool_use_id}
                if block.content:
                    result["content"] = block.content
                if block.is_error:
                    result["is_error"] = True
                results.append(result)
            elif isinstance(block, TextBlock):
                if block.text.strip():  # the API rejects empty text blocks
                    others.append({"type": "text", "text": block.text})
            elif isinstance(block, ToolUseBlock):
                others.append(
                    {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
                )
            elif block.provider == PROVIDER_NAME and index > loop_start:
                others.append(block.data)
                replayed = True
        # Tool results must lead a user message: text after them reads as a follow-up.
        blocks = results + others
        if blocks:
            out.append({"role": message.role, "content": blocks})
    return out, replayed


def _current_turn_start(messages: list[Message]) -> int:
    """Index of the user message that opened the current turn.

    A user message that carries anything besides tool results starts a turn. Without one
    in the window nothing can be proven about the prefix, so nothing is replayed.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.role == "user" and any(
            not isinstance(block, ToolResultBlock) for block in message.content
        ):
            return index
    return len(messages)


def _final_content(
    blocks: list[Any], tools: dict[int, _PendingTool], *, refused: bool
) -> list[ContentBlock]:
    """The assistant turn as contract blocks, in the order the model produced them."""
    content: list[ContentBlock] = []
    for index, block in enumerate(blocks):
        if block.type == "text":
            if block.text:
                content.append(TextBlock(text=block.text))
        elif block.type == "tool_use":
            pending = tools.get(index)
            # Never hand out tool calls from a refused turn.
            if pending is not None and pending.block is not None and not refused:
                content.append(pending.block)
        else:
            content.append(OpaqueBlock(provider=PROVIDER_NAME, data=block.to_dict(mode="json")))
    return content


# ---------------------------------------------------------------------- errors


def map_error(exc: anthropic.APIError, model: str) -> LLMError:
    """Translate an SDK exception into the gateway's error taxonomy."""
    retry_after_s: float | None = None
    if isinstance(exc, anthropic.APITimeoutError):
        kind = LLMErrorKind.TIMEOUT
    elif isinstance(exc, anthropic.APIConnectionError):
        kind = LLMErrorKind.CONNECTION
    elif isinstance(exc, anthropic.APIStatusError):
        kind = _status_kind(exc)
        retry_after_s = retry_after_seconds(exc.response.headers)
    else:
        # For example a response body that does not match the API schema.
        kind = LLMErrorKind.SERVER_ERROR
    return LLMError(
        kind,
        str(exc.message)[:_MAX_ERROR_CHARS],
        provider=PROVIDER_NAME,
        model=model,
        retry_after_s=retry_after_s,
    )


def _status_kind(exc: anthropic.APIStatusError) -> LLMErrorKind:
    if exc.error_code in _SPEND_CAP_CODES:
        return LLMErrorKind.AUTH
    if isinstance(exc, anthropic.RateLimitError):
        return LLMErrorKind.RATE_LIMIT
    if isinstance(exc, anthropic.OverloadedError):
        return LLMErrorKind.OVERLOADED
    if isinstance(
        exc,
        anthropic.AuthenticationError
        | anthropic.PermissionDeniedError
        | anthropic.PaymentRequiredError,
    ):
        return LLMErrorKind.AUTH
    if isinstance(exc, anthropic.RequestTimeoutError | anthropic.GatewayTimeoutError):
        return LLMErrorKind.TIMEOUT
    if exc.status_code >= 500:
        return LLMErrorKind.SERVER_ERROR
    if exc.status_code >= 400:
        return LLMErrorKind.BAD_REQUEST
    return _KIND_BY_ERROR_TYPE.get(exc.type or "", LLMErrorKind.SERVER_ERROR)
