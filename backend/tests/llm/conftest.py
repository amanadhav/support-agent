"""Shared fixtures for the LLM gateway tests. Everything here runs offline."""

from __future__ import annotations

import os

import pytest

from app.contracts.domain import Message, TextBlock
from app.contracts.llm import LLMRequest
from app.llm.settings import LLMSettings

from .fakes import FakeClock, RecordingSleep

_VENDOR_VARS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL")


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's real keys and LLM_ overrides out of every test."""
    for name in list(os.environ):
        if name.startswith("LLM_") or name in _VENDOR_VARS:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def settings_factory():
    """Build LLMSettings from explicit values only, never from .env files."""

    def build(**values: object) -> LLMSettings:
        return LLMSettings(_env_file=None, **values)  # type: ignore[arg-type]

    return build


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def sleep(clock: FakeClock) -> RecordingSleep:
    return RecordingSleep(clock)


def user_request(text: str = "How do refunds work?", **overrides: object) -> LLMRequest:
    values: dict[str, object] = {
        "system": "You are the Nimbus support agent.",
        "messages": [Message(role="user", content=[TextBlock(text=text)])],
    }
    values.update(overrides)
    return LLMRequest(**values)  # type: ignore[arg-type]
