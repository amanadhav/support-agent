"""Live smoke tests against the real providers. Excluded from the default run.

Run with `uv run pytest -m live` and the vendor keys in the environment.
"""

from __future__ import annotations

import os

import pytest
from pydantic import BaseModel

from app.contracts.domain import Message, TextBlock
from app.contracts.llm import LLMRequest, MessageEnd, TextDelta, ToolSpec, ToolUseComplete
from app.llm.factory import build_gateway
from app.llm.settings import LLMSettings

from .fakes import drain

pytestmark = pytest.mark.live

LOOKUP = ToolSpec(
    name="get_subscription",
    description="Look up the subscription of a customer by id.",
    input_schema={
        "type": "object",
        "properties": {"customer_id": {"type": "string"}},
        "required": ["customer_id"],
    },
)


# Read at import time: the autouse fixture in conftest clears the environment per test.
_KEYS = {name: os.environ.get(name) for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")}


def _gateway(provider: str, key_name: str):
    if not _KEYS[key_name]:
        pytest.skip(f"{key_name} is not set")
    return build_gateway(
        LLMSettings(_env_file=None, provider=provider, **{key_name: _KEYS[key_name]})
    )


def _ask(text: str, **extra: object) -> LLMRequest:
    return LLMRequest(
        system="You are a terse support agent. Use tools when they apply.",
        messages=[Message(role="user", content=[TextBlock(text=text)])],
        max_tokens=300,
        **extra,  # type: ignore[arg-type]
    )


class Sentiment(BaseModel):
    label: str
    score: float


@pytest.mark.parametrize(
    ("provider", "key_name"), [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")]
)
async def test_streamed_call_with_a_tool(provider: str, key_name: str) -> None:
    gateway = _gateway(provider, key_name)
    request = _ask("Look up the subscription for customer cus_42.", tools=[LOOKUP])

    events = await drain(gateway.stream(request))

    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert end.stop_reason == "tool_use"
    ((call,),) = [[e.block] for e in events if isinstance(e, ToolUseComplete)]
    assert call.name == "get_subscription"
    assert call.input == {"customer_id": "cus_42"}
    assert end.record.usage.input_tokens > 0
    assert end.record.provider == provider


@pytest.mark.parametrize(
    ("provider", "key_name"), [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")]
)
async def test_streamed_text_call(provider: str, key_name: str) -> None:
    gateway = _gateway(provider, key_name)

    events = await drain(gateway.stream(_ask("Reply with the single word: ready")))

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert "ready" in text.lower()
    assert isinstance(events[-1], MessageEnd)


@pytest.mark.parametrize(
    ("provider", "key_name"), [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")]
)
async def test_structured_call(provider: str, key_name: str) -> None:
    gateway = _gateway(provider, key_name)
    request = _ask("Classify the sentiment of: 'I love this product'. Score from 0 to 1.")

    value, record = await gateway.structured(request, Sentiment)

    assert value.label
    assert 0.0 <= value.score <= 1.0
    assert record.provider == provider
