"""MockProvider: a deterministic offline stand-in for a real model.

With `LLM_PROVIDER=mock` (or no API key at all) the whole product runs against this
provider: CI, frontend work, and demos need no network and cost nothing. It streams like
a real model, calls tools, and reports plausible token usage, but everything it says is
decided by small rules over the request. The same request always gets the same answer.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

from app.contracts.domain import (
    ContentBlock,
    OpaqueBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)
from app.contracts.llm import (
    LLMRequest,
    LLMStreamEvent,
    MessageEnd,
    TextDelta,
    ToolUseComplete,
    ToolUseStart,
)

from ..providers.base import ModelMap, draft_record
from .rules import DEFAULT_RULES, MockReply, MockToolCall, Rule
from .structured import DEFAULT_REGISTRY, StructuredRegistry
from .view import RequestView

PROVIDER_NAME = "mock"
STANDBY_NAME = "mock-standby"
MOCK_MODELS = ModelMap(agent="mock-agent", fast="mock-fast")
# A second target, so chaos can show retries and fallback hops without any real provider.
STANDBY_MODELS = ModelMap(agent="mock-agent-standby", fast="mock-fast-standby")
FREE_MODELS = frozenset(
    {MOCK_MODELS.agent, MOCK_MODELS.fast, STANDBY_MODELS.agent, STANDBY_MODELS.fast}
)

Sleep = Callable[[float], Awaitable[None]]

_CHARS_PER_TOKEN = 4
_CHUNK_CHARS = 14
_WORD = re.compile(r"\S+\s*")
_NOTHING_TO_SAY = MockReply(text="I am not sure how to help with that. Could you rephrase it?")


class MockProvider:
    """`LLMProvider` that needs no network, no key, and no model."""

    def __init__(
        self,
        *,
        name: str = PROVIDER_NAME,
        models: ModelMap = MOCK_MODELS,
        rules: Sequence[Rule] = DEFAULT_RULES,
        structured: StructuredRegistry | None = None,
        delay_ms: int = 15,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.name = name
        self._models = models
        self._rules = tuple(rules)
        self._structured = structured if structured is not None else DEFAULT_REGISTRY
        self._delay_s = delay_ms / 1000.0
        self._sleep = sleep

    def model_for(self, role: str) -> str:
        return self._models.for_role(role)

    async def stream(
        self, request: LLMRequest, *, model: str
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        reply = self._decide(request)
        content: list[ContentBlock] = []

        for chunk in _chunks(reply.text):
            await self._pace()
            yield TextDelta(text=chunk)
        if reply.text:
            content.append(TextBlock(text=reply.text))

        for index, tool_call in enumerate(reply.tool_calls):
            await self._pace()
            block = ToolUseBlock(
                id=_call_id(request, index, tool_call),
                name=tool_call.name,
                input=tool_call.input,
            )
            yield ToolUseStart(id=block.id, name=block.name)
            yield ToolUseComplete(block=block)
            content.append(block)

        stop_reason = "tool_use" if reply.tool_calls else "end_turn"
        yield MessageEnd(
            stop_reason=stop_reason,
            content=content,
            record=draft_record(
                provider=self.name,
                model=model,
                request=request,
                usage=_usage(request, reply),
                stop_reason=stop_reason,
            ),
        )

    def _decide(self, request: LLMRequest) -> MockReply:
        if request.response_schema is not None:
            payload = self._structured.respond(request)
            return MockReply(text=json.dumps(payload, sort_keys=True))
        view = RequestView(request)
        for rule in self._rules:
            reply = rule(view)
            if reply is not None:
                return reply
        return _NOTHING_TO_SAY

    async def _pace(self) -> None:
        if self._delay_s > 0:
            await self._sleep(self._delay_s)


def _chunks(text: str) -> list[str]:
    """Split text into small word-aligned pieces, the way a model streams tokens."""
    chunks: list[str] = []
    current = ""
    for word in _WORD.findall(text):
        current += word
        if len(current) >= _CHUNK_CHARS:
            chunks.append(current)
            current = ""
    if current:
        chunks.append(current)
    return chunks


def _call_id(request: LLMRequest, index: int, tool_call: MockToolCall) -> str:
    """A stable id: the same request produces the same tool call ids on every run."""
    seed = json.dumps(
        [len(request.messages), index, tool_call.name, tool_call.input], sort_keys=True
    )
    return "toolu_mock_" + hashlib.sha1(seed.encode()).hexdigest()[:12]


def _usage(request: LLMRequest, reply: MockReply) -> Usage:
    """Plausible token counts at about four characters per token.

    The system prompt is reported the way prompt caching would bill it: written to the
    cache on the first call of a conversation and read from it afterwards.
    """
    system_tokens = _tokens(request.system)
    prompt_chars = len(request.context or "")
    prompt_chars += sum(
        len(tool.name) + len(tool.description) + len(json.dumps(tool.input_schema))
        for tool in request.tools
    )
    for message in request.messages:
        for block in message.content:
            if isinstance(block, TextBlock):
                prompt_chars += len(block.text)
            elif isinstance(block, ToolUseBlock):
                prompt_chars += len(block.name) + len(json.dumps(block.input))
            elif isinstance(block, ToolResultBlock):
                prompt_chars += len(block.content)
            elif isinstance(block, OpaqueBlock):
                prompt_chars += len(json.dumps(block.data))
    output_chars = len(reply.text) + sum(
        len(tool_call.name) + len(json.dumps(tool_call.input)) for tool_call in reply.tool_calls
    )
    first_call = len(request.messages) <= 1
    return Usage(
        input_tokens=max(prompt_chars // _CHARS_PER_TOKEN, 1),
        output_tokens=max(output_chars // _CHARS_PER_TOKEN, 1),
        cache_read_tokens=0 if first_call else system_tokens,
        cache_write_tokens=system_tokens if first_call else 0,
    )


def _tokens(text: str) -> int:
    return len(text) // _CHARS_PER_TOKEN
