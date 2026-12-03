"""Composition root: the only module that wires concrete implementations together.

Everything else depends on the protocols in `app.contracts.interfaces`. Transports
(the REST API, the voice WebSocket) receive a `Container` and never build their own
dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter

from app.contracts.api import DemoAccount, VoiceCapabilities
from app.contracts.interfaces import (
    AgentRunner,
    LLMGateway,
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
    voice_capabilities: VoiceCapabilities = field(default_factory=VoiceCapabilities)
    # Routers served next to the REST API, for example the voice WebSocket. Build each
    # one with the dependencies it needs before adding it here: `create_app` only
    # includes them.
    extra_routers: list[APIRouter] = field(default_factory=list)


def build_container(settings: AppSettings | None = None) -> Container:
    """Wire the application from settings (read from the environment when omitted)."""
    settings = settings or AppSettings()
    if settings.runner == "agent":
        raise ConfigurationError(
            "APP_RUNNER=agent is not available yet: the agent runner is not wired into "
            "this build. Use APP_RUNNER=fixture."
        )
    session_store = build_session_store(settings)
    trace_store = InMemoryTraceStore(max_per_session=settings.trace_retention_per_session)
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
