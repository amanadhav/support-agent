"""Composition root: the only module that wires concrete implementations together.

Everything else depends on the protocols in `app.contracts.interfaces`. Transports
(the REST API, the voice WebSocket) receive a `Container` and never build their own
dependencies.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter

from app.contracts.api import DemoAccount, RagInfo, VoiceCapabilities
from app.contracts.domain import ChaosFlags, RetrievalResult, Tier
from app.contracts.interfaces import (
    AgentRunner,
    LLMGateway,
    RetrievalError,
    Retriever,
    SessionStore,
    ToolRegistry,
    TraceStore,
)
from app.core.app_settings import AppSettings
from app.core.errors import ConfigurationError
from app.devtools import FIXTURE_DEMO_ACCOUNTS, FixtureRunner
from app.observability import InMemoryTraceStore
from app.sessions import build_session_store

logger = logging.getLogger(__name__)


@dataclass
class Container:
    settings: AppSettings
    session_store: SessionStore
    trace_store: TraceStore
    runner: AgentRunner
    # Optional until the agent runner is wired. The API reports each missing one as
    # "not configured" instead of failing.
    llm: LLMGateway | None = None
    retriever: Retriever | None = None
    tools: ToolRegistry | None = None
    demo_accounts: list[DemoAccount] = field(default_factory=list)
    rag_info: RagInfo | None = None  # what /api/config reports about retrieval
    voice_capabilities: VoiceCapabilities = field(default_factory=VoiceCapabilities)
    # Routers served next to the REST API, for example the voice WebSocket. Build each
    # one with the dependencies it needs before adding it here: `create_app` only
    # includes them.
    extra_routers: list[APIRouter] = field(default_factory=list)


def build_container(settings: AppSettings | None = None) -> Container:
    """Wire the application from settings (read from the environment when omitted)."""
    settings = settings or AppSettings()
    session_store = build_session_store(settings)
    trace_store = InMemoryTraceStore(max_per_session=settings.trace_retention_per_session)
    if settings.runner == "agent":
        return _build_agent_container(settings, session_store, trace_store)
    runner = FixtureRunner(
        session_store=session_store, trace_store=trace_store, speed=settings.fixture_speed
    )
    return Container(
        settings=settings,
        session_store=session_store,
        trace_store=trace_store,
        runner=runner,
        demo_accounts=list(FIXTURE_DEMO_ACCOUNTS),
    )


def _build_agent_container(
    settings: AppSettings, session_store: SessionStore, trace_store: TraceStore
) -> Container:
    """Wire the real agent: LLM gateway, policy retriever, and CRM tool registry.

    Imports are local so the fixture runner keeps working in a build without these modules.
    """
    try:
        from app.llm.factory import build_gateway
        from app.llm.mock import register_structured
        from app.rag.factory import build_retriever, rag_info
        from app.tools.factory import build_tool_registry
    except ImportError as error:
        raise ConfigurationError(
            f"APP_RUNNER=agent needs the llm, rag, and tools modules ({error}). "
            "Use APP_RUNNER=fixture."
        ) from error

    from app.agent import AgentOrchestrator, AgentSettings, register_mock_responders

    llm = build_gateway()
    if llm.describe().get("mock"):
        register_mock_responders(register_structured)

    retriever: Retriever
    try:
        retriever = build_retriever()
    except RetrievalError as error:
        # Start anyway: every turn records a retrieval_down fallback and answers without
        # passages, which is better than refusing to serve at all.
        logger.error("policy retrieval is unavailable, starting without it: %s", error)
        retriever = _UnavailableRetriever(str(error))
    try:
        rag = rag_info()
    except Exception:
        logger.exception("could not describe the retrieval engine for /api/config")
        rag = None

    tools = build_tool_registry()
    runner = AgentOrchestrator(
        llm=llm,
        retriever=retriever,
        tools=tools,
        session_store=session_store,
        trace_store=trace_store,
        settings=AgentSettings(),
    )
    return Container(
        settings=settings,
        session_store=session_store,
        trace_store=trace_store,
        runner=runner,
        llm=llm,
        retriever=retriever,
        tools=tools,
        demo_accounts=tools.demo_accounts(),
        rag_info=rag,
    )


class _UnavailableRetriever:
    """Stands in when the vector store could not be opened at startup."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    async def search(
        self,
        query: str,
        *,
        tier: Tier | None = None,
        top_k: int | None = None,
        chaos: ChaosFlags | None = None,
    ) -> RetrievalResult:
        raise RetrievalError(self._reason)

    async def health(self) -> dict[str, Any]:
        return {"status": "down", "detail": self._reason}
