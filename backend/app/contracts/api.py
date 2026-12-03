"""REST request and response models."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from .domain import (
    Channel,
    ChaosFlags,
    ContractModel,
    CustomerContext,
    DisplayMessage,
    PendingAction,
    SessionTotals,
    Ticket,
)
from .interfaces import ActionDecision


class ChatStreamRequest(ContractModel):
    """Body of POST /api/chat/stream. The response is a text/event-stream of AgentEvent."""

    session_id: str | None = None
    message: str = Field(min_length=1, max_length=4000)
    channel: Channel = Channel.CHAT
    client_message_id: str | None = None
    action_decision: ActionDecision | None = None
    chaos: ChaosFlags | None = None


class SessionSnapshot(ContractModel):
    """GET /api/sessions/{id}. Enough to restore the UI after a reload."""

    session_id: str
    created_at: datetime
    updated_at: datetime
    customer: CustomerContext | None = None
    transcript: list[DisplayMessage] = Field(default_factory=list)
    pending_action: PendingAction | None = None
    tickets: list[Ticket] = Field(default_factory=list)
    turn_count: int = 0
    chaos: ChaosFlags = Field(default_factory=ChaosFlags)
    totals: SessionTotals = Field(default_factory=SessionTotals)


class InterruptRequest(ContractModel):
    """POST /api/sessions/{id}/interrupt."""

    turn_id: str | None = None
    heard_text: str | None = None


class InterruptResponse(ContractModel):
    interrupted: bool


class HealthCheck(ContractModel):
    status: Literal["ok", "degraded", "down"]
    detail: str | None = None


class HealthResponse(ContractModel):
    status: Literal["ok", "degraded", "down"]
    version: str
    checks: dict[str, HealthCheck] = Field(default_factory=dict)


class DemoAccount(ContractModel):
    email: str
    name: str
    tier: str
    pin_hint: str
    scenario: str


class VoiceCapabilities(ContractModel):
    browser: bool = True  # Web Speech API engine, always offered
    server: bool = False  # hosted speech pipeline, needs provider keys
    stt: str | None = None
    tts: str | None = None
    input_sample_rate: int | None = None
    output_sample_rate: int | None = None


class RagInfo(ContractModel):
    strategy: str
    embedding_model: str
    top_k: int
    high_threshold: float
    low_threshold: float
    documents: int | None = None
    chunks: int | None = None


class ConfigResponse(ContractModel):
    """GET /api/config. Capabilities the UI adapts to."""

    version: str
    mock_llm: bool
    llm: dict[str, Any] = Field(default_factory=dict)  # LLMGateway.describe()
    rag: RagInfo | None = None
    voice: VoiceCapabilities = Field(default_factory=VoiceCapabilities)
    chaos_enabled: bool = True
    demo_accounts: list[DemoAccount] = Field(default_factory=list)
