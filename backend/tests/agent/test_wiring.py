"""Composition root wiring for APP_RUNNER=agent.

The llm, rag, and tools modules land in their own branches. Until all three are present
the end-to-end test is skipped and the container must refuse the agent runner clearly.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from app.contracts.events import AgentEvent
from app.contracts.interfaces import TurnRequest
from app.core.app_settings import AppSettings
from app.core.errors import ConfigurationError

from .conftest import assert_contract

MODULES = ("app.llm.factory", "app.rag.factory", "app.tools.factory")


def _available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def test_agent_is_the_default_runner() -> None:
    assert AppSettings(_env_file=None).runner == "agent"


@pytest.mark.skipif(
    all(_available(name) for name in MODULES), reason="the agent modules are present"
)
def test_missing_modules_give_a_clear_configuration_error() -> None:
    from app.container import build_container

    with pytest.raises(ConfigurationError, match="APP_RUNNER=fixture"):
        build_container(AppSettings(_env_file=None, runner="agent"))


async def test_container_builds_a_working_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in MODULES:
        pytest.importorskip(name)
    from app.agent import AgentOrchestrator
    from app.container import build_container

    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LLM_MOCK_DELAY_MS", "0")
    monkeypatch.setenv("RAG_EMBEDDINGS_PROVIDER", "hash")
    monkeypatch.setenv("RAG_QDRANT_PATH", str(tmp_path / "qdrant"))
    monkeypatch.delenv("QDRANT_URL", raising=False)

    container = build_container(AppSettings(_env_file=None, runner="agent"))

    assert isinstance(container.runner, AgentOrchestrator)
    assert container.llm is not None and container.llm.describe().get("mock") is True
    assert container.retriever is not None and container.tools is not None
    assert container.demo_accounts
    assert container.rag_info is not None and container.rag_info.chunks

    events: list[AgentEvent] = [
        event
        async for event in container.runner.run_turn(
            TurnRequest(text="How long do I have to request a refund?")
        )
    ]
    assert_contract(events)
