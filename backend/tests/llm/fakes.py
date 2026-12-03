"""Test doubles for the gateway: a scripted provider, a fake clock, and a recording sleep."""

from __future__ import annotations

import asyncio
import random
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

from app.contracts.domain import ContentBlock, TextBlock, ToolUseBlock, Usage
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
from app.llm.providers.base import ModelMap, draft_record

Step = Callable[["ScriptedProvider", LLMRequest, str], AsyncIterator[LLMStreamEvent]]


class FakeClock:
    """Monotonic milliseconds that only move when a test says so."""

    def __init__(self) -> None:
        self.now_ms = 0.0

    def __call__(self) -> float:
        return self.now_ms

    def advance(self, ms: float) -> None:
        self.now_ms += ms


class RecordingSleep:
    """Stands in for asyncio.sleep: records the delay and moves the fake clock instead."""

    def __init__(self, clock: FakeClock | None = None) -> None:
        self.calls: list[float] = []
        self._clock = clock

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        if self._clock is not None:
            self._clock.advance(seconds * 1000.0)


class UpperBoundRandom(random.Random):
    """Jitter that always picks the ceiling, so backoff schedules are exact in tests."""

    def uniform(self, a: float, b: float) -> float:
        return b


class ScriptedProvider:
    """An LLMProvider that replays one scripted step per call, per model.

    When the script for a model runs out, calls succeed with a short text answer.
    """

    def __init__(
        self,
        name: str = "primary",
        *,
        models: ModelMap | None = None,
        scripts: dict[str, Iterable[Step]] | None = None,
    ) -> None:
        self.name = name
        self.models = models or ModelMap(
            agent="agent-model", fast="fast-model", agent_fallback="backup-model"
        )
        self.calls: list[tuple[str, LLMRequest]] = []
        self.closed_streams = 0
        self._scripts = {model: deque(steps) for model, steps in (scripts or {}).items()}

    def model_for(self, role: str) -> str:
        return self.models.for_role(role)

    def models_called(self) -> list[str]:
        return [model for model, _ in self.calls]

    async def stream(self, request: LLMRequest, *, model: str) -> AsyncIterator[LLMStreamEvent]:
        self.calls.append((model, request))
        script = self._scripts.get(model)
        step = script.popleft() if script else ok()
        try:
            async for event in step(self, request, model):
                yield event
        finally:
            self.closed_streams += 1


def _end(
    provider: ScriptedProvider,
    request: LLMRequest,
    model: str,
    *,
    content: list[ContentBlock],
    stop_reason: StopReason,
    usage: Usage,
) -> MessageEnd:
    return MessageEnd(
        stop_reason=stop_reason,
        content=content,
        record=draft_record(
            provider=provider.name,
            model=model,
            request=request,
            usage=usage,
            stop_reason=stop_reason,
        ),
    )


def ok(
    text: str = "All good.",
    *,
    chunks: list[str] | None = None,
    usage: Usage | None = None,
    stop_reason: StopReason = "end_turn",
    clock: FakeClock | None = None,
    first_token_ms: float = 0.0,
    total_ms: float = 0.0,
) -> Step:
    """A successful text answer. Optionally moves a fake clock to model latency."""

    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        if clock is not None:
            clock.advance(first_token_ms)
        for chunk in chunks or [text]:
            yield TextDelta(text=chunk)
        if clock is not None:
            clock.advance(total_ms - first_token_ms)
        yield _end(
            provider,
            request,
            model,
            content=[TextBlock(text="".join(chunks) if chunks else text)],
            stop_reason=stop_reason,
            usage=usage or Usage(input_tokens=100, output_tokens=20),
        )

    return step


def tool_call(name: str, tool_input: dict[str, Any], *, call_id: str = "toolu_1") -> Step:
    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        block = ToolUseBlock(id=call_id, name=name, input=tool_input)
        yield ToolUseStart(id=call_id, name=name)
        yield ToolUseComplete(block=block)
        yield _end(
            provider,
            request,
            model,
            content=[block],
            stop_reason="tool_use",
            usage=Usage(input_tokens=50, output_tokens=10),
        )

    return step


def refuse(partial_text: str | None = None) -> Step:
    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        content: list[ContentBlock] = []
        if partial_text:
            yield TextDelta(text=partial_text)
            content.append(TextBlock(text=partial_text))
        yield _end(
            provider,
            request,
            model,
            content=content,
            stop_reason="refusal",
            usage=Usage(input_tokens=30, output_tokens=0),
        )

    return step


def fail(
    kind: LLMErrorKind,
    *,
    message: str | None = None,
    retry_after_s: float | None = None,
    after_text: str | None = None,
) -> Step:
    """Raise an LLMError, optionally after streaming some text first."""

    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        if after_text:
            yield TextDelta(text=after_text)
        raise LLMError(
            kind,
            message or f"scripted {kind.value}",
            provider=provider.name,
            model=model,
            retry_after_s=retry_after_s,
        )
        yield  # pragma: no cover - makes this function an async generator

    return step


def crash(exc: Exception) -> Step:
    """Raise something that is not an LLMError, like an adapter bug would."""

    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        raise exc
        yield  # pragma: no cover - makes this function an async generator

    return step


def hang(*, after_text: str | None = None) -> Step:
    """Never finish. Optionally stream some text first, then go silent."""

    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        if after_text:
            yield TextDelta(text=after_text)
        await asyncio.Event().wait()
        yield  # pragma: no cover - never reached

    return step


def drip(interval_s: float) -> Step:
    """Stream a word every `interval_s` seconds, forever."""

    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        while True:
            await asyncio.sleep(interval_s)
            yield TextDelta(text="word ")

    return step


def silent_end() -> Step:
    """End the stream without a MessageEnd, like a dropped connection."""

    async def step(
        provider: ScriptedProvider, request: LLMRequest, model: str
    ) -> AsyncIterator[LLMStreamEvent]:
        yield TextDelta(text="partial")

    return step


async def drain(stream: AsyncIterator[LLMStreamEvent]) -> list[LLMStreamEvent]:
    """Collect every event of a gateway or provider stream."""
    return [event async for event in stream]
