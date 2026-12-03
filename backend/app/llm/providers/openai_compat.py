"""OpenAI-compatible Chat Completions adapter: streaming, tools, structured output.

Works against api.openai.com and against any endpoint that speaks the same protocol
(Groq, the Gemini compatibility endpoint, OpenRouter, Ollama) through `OPENAI_BASE_URL`.
Two dialects cover the differences that matter:

* `openai`: `max_completion_tokens` and `reasoning_effort`, no sampling temperature.
  Current OpenAI models reject sampling parameters, and Chat Completions only accepts
  tools when reasoning is disabled, which is why the default effort is "none".
* `compat`: classic `max_tokens` and `temperature`, no reasoning parameter.

Structured output asks for `json_schema` first. When the endpoint rejects that with a 400
the request is sent once more as `json_object` with the schema spelled out in the prompt,
and the model is remembered so later calls skip the rejected format. That is a corrected
request, not a retry: transient failures are left to the gateway.

Opaque blocks from other providers are dropped when messages are translated.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any, Literal

import httpx2
import openai
from openai.types import CompletionUsage
from openai.types.chat.chat_completion_chunk import ChoiceDeltaToolCall

from app.contracts.domain import ContentBlock, TextBlock, ToolResultBlock, ToolUseBlock, Usage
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
from app.core.ids import new_id

from .base import ModelMap, draft_record, parse_tool_input, resolve_stop_reason, retry_after_seconds

PROVIDER_NAME = "openai"
Dialect = Literal["openai", "compat"]
JsonMode = Literal["schema", "object"]

_TOOL_CHOICE = {"auto": "auto", "none": "none", "any": "required"}
_FINISH_REASONS: dict[str, StopReason] = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "content_filter": "refusal",
}
_MAX_ERROR_CHARS = 300
_SCHEMA_NAME = re.compile(r"[^a-zA-Z0-9_-]")


@dataclass
class _PendingCall:
    """A tool call whose arguments are still streaming."""

    id: str
    announced_id: str | None  # the id the endpoint sent, when it sent one
    name: str = ""
    arguments: str = ""
    started: bool = False
    block: ToolUseBlock | None = None


class OpenAICompatProvider:
    """`LLMProvider` over `openai.AsyncOpenAI`. SDK retries are disabled."""

    name = PROVIDER_NAME

    def __init__(
        self,
        *,
        models: ModelMap,
        api_key: str | None = None,
        base_url: str | None = None,
        client: openai.AsyncOpenAI | None = None,
        dialect: Dialect = "openai",
        reasoning_effort: str | None = "none",
        reasoning_headroom_tokens: int = 1024,
        request_timeout_s: float = 90.0,
        connect_timeout_s: float = 10.0,
    ) -> None:
        base = client or openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=openai.Timeout(request_timeout_s, connect=connect_timeout_s),
        )
        # The gateway owns retries and backoff. The SDK must not retry underneath it.
        self._client = base.with_options(max_retries=0)
        self._models = models
        self._dialect = dialect
        self._effort = reasoning_effort
        self._headroom = reasoning_headroom_tokens
        self._no_json_schema: set[str] = set()

    def model_for(self, role: str) -> str:
        return self._models.for_role(role)

    @property
    def base_url(self) -> str:
        """The endpoint requests go to."""
        return str(self._client.base_url)

    async def stream(
        self, request: LLMRequest, *, model: str
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        mode: JsonMode | None = None
        if request.response_schema is not None:
            mode = "object" if model in self._no_json_schema else "schema"
        try:
            try:
                async for event in self._call(request, model, mode):
                    yield event
            except (openai.BadRequestError, openai.UnprocessableEntityError):
                if mode != "schema":
                    raise
                # A 4xx arrives before any event. Many compatible endpoints do not
                # implement json_schema, so ask again in the format they all understand.
                async for event in self._call(request, model, "object"):
                    yield event
                self._no_json_schema.add(model)
        except LLMError:
            raise
        except openai.APIError as exc:
            raise map_error(exc, model) from exc
        except httpx2.TimeoutException as exc:
            raise self._error(LLMErrorKind.TIMEOUT, f"stream timed out: {exc}", model) from exc
        except httpx2.TransportError as exc:
            raise self._error(
                LLMErrorKind.CONNECTION, f"stream interrupted: {type(exc).__name__}", model
            ) from exc

    async def _call(
        self, request: LLMRequest, model: str, mode: JsonMode | None
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """One streamed request. Raises SDK errors unmapped so `stream` can react to them."""
        text_parts: list[str] = []
        refusal_parts: list[str] = []
        calls: list[_PendingCall] = []
        by_index: dict[int, _PendingCall] = {}
        finish: str | None = None
        usage: CompletionUsage | None = None

        chunks = await self._client.chat.completions.create(**self._params(request, model, mode))
        async with chunks:
            async for chunk in chunks:
                if chunk.usage is not None:
                    usage = chunk.usage
                for choice in chunk.choices:
                    if choice.index != 0:
                        continue
                    if choice.finish_reason:
                        finish = choice.finish_reason
                    delta = choice.delta
                    if delta is None:  # some endpoints close with a bare finish_reason
                        continue
                    if delta.content:
                        text_parts.append(delta.content)
                        yield TextDelta(text=delta.content)
                    if delta.refusal:
                        refusal_parts.append(delta.refusal)
                    for fragment in delta.tool_calls or []:
                        call = _route(fragment, by_index, calls)
                        if not call.started and call.name:
                            call.started = True
                            yield ToolUseStart(id=call.id, name=call.name)
        # Arguments may interleave across calls, so a call is only complete at the end.
        for call in calls:
            parsed = parse_tool_input(call.arguments)
            if parsed is not None and call.started:
                call.block = ToolUseBlock(id=call.id, name=call.name, input=parsed)
                yield ToolUseComplete(block=call.block)

        if finish is None:
            raise self._error(
                LLMErrorKind.CONNECTION, "the stream ended before the model finished", model
            )
        raw_reason = _FINISH_REASONS.get(finish, "end_turn")
        text = "".join(text_parts)
        refusal = "".join(refusal_parts)
        if refusal and not text and not calls:
            raw_reason, text = "refusal", refusal
        refused = raw_reason == "refusal"
        if not refused and any(call.block is None for call in calls):
            raise self._error(
                LLMErrorKind.TRUNCATED, "tool call arguments were cut off or malformed", model
            )

        content: list[ContentBlock] = [TextBlock(text=text)] if text else []
        if not refused:  # never hand out tool calls from a refused turn
            content.extend(call.block for call in calls if call.block is not None)
        stop_reason = resolve_stop_reason(
            raw_reason, has_tool_calls=any(isinstance(b, ToolUseBlock) for b in content)
        )
        yield MessageEnd(
            stop_reason=stop_reason,
            content=content,
            record=draft_record(
                provider=self.name,
                model=model,
                request=request,
                usage=_usage(usage),
                stop_reason=stop_reason,
            ),
        )

    def _params(self, request: LLMRequest, model: str, mode: JsonMode | None) -> dict[str, Any]:
        schema = request.response_schema
        schema_note = _schema_instruction(schema) if schema is not None and mode == "object" else ""
        params: dict[str, Any] = {
            "model": model,
            "messages": to_openai_messages(request, extra_system=schema_note),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self._dialect == "openai":
            # Reasoning tokens count against the cap unless reasoning is switched off.
            reasoning = self._effort != "none"
            params["max_completion_tokens"] = request.max_tokens + (
                self._headroom if reasoning else 0
            )
            if self._effort:
                params["reasoning_effort"] = self._effort
        else:
            params["max_tokens"] = request.max_tokens
            if request.temperature is not None:
                params["temperature"] = request.temperature
        if request.tools:
            params["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in request.tools
            ]
            params["tool_choice"] = _TOOL_CHOICE[request.tool_choice]
        if schema is not None:
            if mode == "schema":
                params["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": _schema_name(schema),
                        "strict": True,
                        "schema": strict_json_schema(schema),
                    },
                }
            else:
                params["response_format"] = {"type": "json_object"}
        return params

    def _error(self, kind: LLMErrorKind, message: str, model: str) -> LLMError:
        return LLMError(kind, message, provider=self.name, model=model)


# ---------------------------------------------------------------------- tool call assembly


def _route(
    fragment: ChoiceDeltaToolCall, by_index: dict[int, _PendingCall], calls: list[_PendingCall]
) -> _PendingCall:
    """Find or create the pending call a streamed fragment belongs to, and apply it.

    Fragments are keyed by `index`. Some compatible endpoints send every call with index
    0, so a fragment that announces a different id also starts a new call.
    """
    call = by_index.get(fragment.index)
    starts_new = call is None or (
        bool(fragment.id) and call.announced_id is not None and fragment.id != call.announced_id
    )
    if call is None or starts_new:
        call = _PendingCall(id=fragment.id or new_id("call"), announced_id=fragment.id or None)
        by_index[fragment.index] = call
        calls.append(call)
    elif fragment.id and call.announced_id is None:
        call.announced_id = fragment.id
    if fragment.function is not None:
        if fragment.function.name:
            call.name = fragment.function.name
        if fragment.function.arguments:
            call.arguments += fragment.function.arguments
    return call


def _usage(usage: CompletionUsage | None) -> Usage:
    """Split prompt tokens into the disjoint uncached, cache-read, and cache-write counts."""
    if usage is None:
        return Usage()  # the endpoint ignored stream_options.include_usage
    details = usage.prompt_tokens_details
    cached = (details.cached_tokens or 0) if details else 0
    written = (details.cache_write_tokens or 0) if details else 0
    return Usage(
        input_tokens=max(usage.prompt_tokens - cached - written, 0),
        output_tokens=usage.completion_tokens,
        cache_read_tokens=cached,
        cache_write_tokens=written,
    )


# ---------------------------------------------------------------------- translation


def to_openai_messages(request: LLMRequest, *, extra_system: str = "") -> list[dict[str, Any]]:
    """Contract messages as Chat Completions messages.

    The stable prompt is the first system message and the volatile per-turn context is a
    second system message after the history. The automatic prefix cache matches whole
    prefixes, so a context that changes after every tool call must come after everything
    that does not: the system prompt, the tools, and the history so far.
    """
    system = "\n\n".join(part for part in (request.system, extra_system) if part and part.strip())
    out: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
    for message in request.messages:
        texts = [b.text for b in message.content if isinstance(b, TextBlock) and b.text.strip()]
        text = "\n\n".join(texts)
        if message.role == "assistant":
            tool_calls = [
                {
                    "id": block.id,
                    "type": "function",
                    "function": {"name": block.name, "arguments": json.dumps(block.input)},
                }
                for block in message.content
                if isinstance(block, ToolUseBlock)
            ]
            if not text and not tool_calls:
                continue  # nothing but another provider's opaque blocks
            entry: dict[str, Any] = {"role": "assistant", "content": text or None}
            if tool_calls:
                entry["tool_calls"] = tool_calls
            out.append(entry)
            continue
        # Tool results must directly follow the assistant message that asked for them.
        out.extend(
            {"role": "tool", "tool_call_id": block.tool_use_id, "content": block.content}
            for block in message.content
            if isinstance(block, ToolResultBlock)
        )
        if text:
            out.append({"role": "user", "content": text})
    if request.context and request.context.strip():
        out.append({"role": "system", "content": request.context})
    return out


def strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of `schema` that satisfies strict structured outputs.

    Strict mode wants every object closed (`additionalProperties: false`) with all of its
    properties required, and does not allow keywords next to a `$ref`.
    """
    root = copy.deepcopy(schema)
    return _strict(root, root)


def _strict(node: Any, root: dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_strict(item, root) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and len(node) > 1 and ref.startswith("#/"):
        # Inline the reference so its siblings (a description, a default) can stay.
        target: Any = root
        for key in ref[2:].split("/"):
            target = target[key]
        node = {**copy.deepcopy(target), **{k: v for k, v in node.items() if k != "$ref"}}
    for key in ("$defs", "definitions", "properties"):
        if isinstance(node.get(key), dict):
            node[key] = {name: _strict(sub, root) for name, sub in node[key].items()}
    for key in ("items", "anyOf", "allOf", "oneOf"):
        if key in node:
            node[key] = _strict(node[key], root)
    if isinstance(node.get("properties"), dict):
        node["required"] = list(node["properties"])
        node["additionalProperties"] = False
    elif node.get("type") == "object":
        node.setdefault("additionalProperties", False)
    if "default" in node and node["default"] is None:
        del node["default"]  # the value stays nullable, and null is what the model emits
    return node


def _schema_name(schema: dict[str, Any]) -> str:
    title = schema.get("title")
    name = _SCHEMA_NAME.sub("_", title)[:64] if isinstance(title, str) else ""
    return name or "response"


def _schema_instruction(schema: dict[str, Any]) -> str:
    return (
        "Respond with a single JSON object and nothing else. "
        "It must conform to this JSON Schema:\n" + json.dumps(schema, sort_keys=True)
    )


# ---------------------------------------------------------------------- errors


def map_error(exc: openai.APIError, model: str) -> LLMError:
    """Translate an SDK exception into the gateway's error taxonomy."""
    retry_after_s: float | None = None
    if isinstance(exc, openai.APITimeoutError):
        kind = LLMErrorKind.TIMEOUT
    elif isinstance(exc, openai.APIConnectionError):
        kind = LLMErrorKind.CONNECTION
    elif isinstance(exc, openai.APIStatusError):
        kind = _status_kind(exc)
        retry_after_s = retry_after_seconds(exc.response.headers)
    else:
        # An error payload inside a 200 stream, or a response that fails validation.
        kind = LLMErrorKind.SERVER_ERROR
    return LLMError(
        kind,
        str(exc.message)[:_MAX_ERROR_CHARS],
        provider=PROVIDER_NAME,
        model=model,
        retry_after_s=retry_after_s,
    )


def _status_kind(exc: openai.APIStatusError) -> LLMErrorKind:
    status = exc.status_code
    if status == 429:
        # An exhausted quota does not clear by waiting: move on instead of retrying.
        if exc.code == "insufficient_quota":
            return LLMErrorKind.AUTH
        return LLMErrorKind.RATE_LIMIT
    if status in (401, 402, 403):
        return LLMErrorKind.AUTH
    if status in (408, 504):
        return LLMErrorKind.TIMEOUT
    if status in (503, 529):
        return LLMErrorKind.OVERLOADED
    if status >= 500:
        return LLMErrorKind.SERVER_ERROR
    return LLMErrorKind.BAD_REQUEST
