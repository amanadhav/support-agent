"""Shared domain models.

This package is the frozen contract between backend modules and between the backend and
the frontend. Feature modules import from here and never from each other's internals.
Change it only through a dedicated contract pull request.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ContractModel(BaseModel):
    """Base for every contract model. Unknown fields are rejected so producers cannot drift."""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- enums


class Channel(StrEnum):
    CHAT = "chat"
    VOICE = "voice"


class Tier(StrEnum):
    FREE = "free"
    PRO = "pro"
    ENTERPRISE = "enterprise"


class VerificationLevel(StrEnum):
    NONE = "none"  # nobody identified yet
    EMAIL = "email"  # email matched: read-only account lookups are allowed
    PIN = "pin"  # email and PIN digits matched: sensitive actions are allowed


class ConfidenceBand(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


StepKind = Literal[
    "intake",
    "intent",
    "retrieval",
    "gate",
    "reasoning",
    "tool",
    "verification",
    "finalize",
    "fallback",
]
StepStatus = Literal["running", "done", "error", "skipped"]
TurnStatus = Literal["completed", "interrupted", "failed", "escalated", "declined"]


# --------------------------------------------------------------------------- customer and session


class CustomerContext(ContractModel):
    """What the session knows about the verified customer. Built up by tool results."""

    customer_id: str
    name: str
    email: str
    company: str | None = None
    tier: Tier
    verification: VerificationLevel = VerificationLevel.EMAIL
    subscription_status: str | None = None
    contract_status: str | None = None


class ChaosFlags(ContractModel):
    """Failure injection switches used to demonstrate resilience. Demo and test only."""

    llm_timeout: bool = False  # the primary model call hangs past its timeout
    llm_rate_limit: bool = False  # the primary model answers 429
    llm_server_error: bool = False  # the primary model answers 5xx
    llm_all_down: bool = False  # every provider in the chain fails: degraded mode
    tool_failure: Literal["off", "once", "always"] = "off"
    tool_failure_target: str | None = None  # tool name, or None for any tool
    tool_slow_ms: int = Field(default=0, ge=0, le=30_000)
    retrieval_down: bool = False
    sticky: bool = False  # when false the flags reset after the next turn

    def any_active(self) -> bool:
        return (
            self.llm_timeout
            or self.llm_rate_limit
            or self.llm_server_error
            or self.llm_all_down
            or self.tool_failure != "off"
            or self.tool_slow_ms > 0
            or self.retrieval_down
        )


class PendingAction(ContractModel):
    """A side-effectful action the agent proposed and the customer has not confirmed yet."""

    action_id: str
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    summary: str  # one sentence shown on the confirmation card and read out in voice
    proposed_turn: int  # session turn index at proposal time: execution needs a later turn
    created_at: datetime
    expires_at: datetime | None = None


class Ticket(ContractModel):
    ticket_id: str
    reason: str
    summary: str
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    queue: str = "tier2"
    created_at: datetime


class Usage(ContractModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class TurnTotals(ContractModel):
    latency_ms: float = 0.0
    ttft_ms: float | None = None  # time from request to the first assistant text delta
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    llm_calls: int = 0
    tool_calls: int = 0


class SessionTotals(ContractModel):
    turns: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    total_latency_ms: float = 0.0


# --------------------------------------------------------------------------- messages


class TextBlock(ContractModel):
    type: Literal["text"] = "text"
    text: str


class ToolUseBlock(ContractModel):
    type: Literal["tool_use"] = "tool_use"
    id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)


class ToolResultBlock(ContractModel):
    type: Literal["tool_result"] = "tool_result"
    tool_use_id: str
    content: str
    is_error: bool = False


class OpaqueBlock(ContractModel):
    """Provider-specific block (for example reasoning state).

    It must be replayed verbatim to the provider that produced it and dropped for any other.
    """

    type: Literal["opaque"] = "opaque"
    provider: str
    data: dict[str, Any]


ContentBlock = Annotated[
    TextBlock | ToolUseBlock | ToolResultBlock | OpaqueBlock,
    Field(discriminator="type"),
]


class Message(ContractModel):
    """Model-facing conversation message. Provider adapters translate to and from this shape."""

    role: Literal["user", "assistant"]
    content: list[ContentBlock]


class Citation(ContractModel):
    n: int  # 1-based marker that appears in the answer text as [n]
    chunk_id: str
    doc_id: str
    title: str
    section: str


class DisplayMessage(ContractModel):
    """User-facing transcript entry. Chat and voice turns share one transcript."""

    id: str
    role: Literal["user", "assistant"]
    text: str
    channel: Channel
    turn_id: str
    created_at: datetime
    interrupted: bool = False
    citations: list[Citation] = Field(default_factory=list)


# --------------------------------------------------------------------------- retrieval


class RetrievedChunk(ContractModel):
    chunk_id: str
    doc_id: str
    title: str
    section: str
    tier: str  # "all" or a Tier value
    text: str
    rank: int  # 1-based position after fusion
    score: float  # fused ranking score: only comparable within one result
    dense_score: float | None = None  # cosine similarity: this is what confidence is based on
    sparse_score: float | None = None


class Confidence(ContractModel):
    band: ConfidenceBand
    score: float  # calibrated 0..1 signal used for banding
    high_threshold: float
    low_threshold: float
    reason: str | None = None  # short human readable explanation shown in the drawer


class RetrievalResult(ContractModel):
    query: str
    tier_filter: str | None = None
    strategy: str  # for example "hybrid-rrf" or "dense"
    hits: list[RetrievedChunk] = Field(default_factory=list)
    confidence: Confidence
    latency_ms: float = 0.0


# --------------------------------------------------------------------------- trace records


class LLMCallRecord(ContractModel):
    call_id: str
    purpose: str  # intent | agent | verify | summary
    provider: str
    model: str
    status: Literal["ok", "error"]
    attempts: int = 1
    ttft_ms: float | None = None
    latency_ms: float = 0.0
    usage: Usage = Field(default_factory=Usage)
    cost_usd: float = 0.0
    stop_reason: str | None = None
    error_kind: str | None = None
    fallback_from: str | None = None  # "provider/model" this call replaced, when it is a fallback
    start_ms: float = 0.0  # offset from turn start


class ToolError(ContractModel):
    code: str  # for example NOT_VERIFIED, UPSTREAM_TIMEOUT, INVALID_INPUT, NOT_ELIGIBLE
    message: str
    retryable: bool = False


class ToolCallRecord(ContractModel):
    call_id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)  # PII-redacted
    status: Literal["ok", "error", "denied", "needs_confirmation"]
    output: dict[str, Any] | None = None  # PII-redacted
    error: ToolError | None = None
    attempts: int = 1
    latency_ms: float = 0.0
    start_ms: float = 0.0  # offset from turn start


class Span(ContractModel):
    span_id: str
    kind: StepKind
    label: str
    status: StepStatus
    start_ms: float  # offset from turn start
    latency_ms: float | None = None
    detail: str | None = None


class PromptTrace(ContractModel):
    """What the agent model saw on its final call of the turn. PII-redacted."""

    system: str
    context: str | None = None
    messages: list[Message] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)


class VerificationRecord(ContractModel):
    verdict: Literal["grounded", "ungrounded", "skipped", "error"]
    unsupported_claims: list[str] = Field(default_factory=list)
    outcome: Literal["none", "regenerated", "escalated"] = "none"
    latency_ms: float | None = None


class GuardrailRecord(ContractModel):
    kind: Literal["out_of_scope", "low_confidence", "ungrounded", "prompt_injection", "unsafe"]
    outcome: Literal["declined", "escalated", "regenerated", "flagged"]
    detail: str


class FallbackRecord(ContractModel):
    reason: Literal[
        "timeout",
        "rate_limit",
        "overloaded",
        "server_error",
        "connection",
        "refusal",
        "truncated",
        "circuit_open",
        "tool_failure",
        "retrieval_down",
    ]
    from_target: str  # "provider/model", a tool name, or "retrieval"
    to_target: str  # "provider/model", "retry", or "degraded"
    user_notice: str | None = None


class Trace(ContractModel):
    """Everything the observability drawer shows for one turn."""

    turn_id: str
    session_id: str
    channel: Channel
    status: TurnStatus
    started_at: datetime
    ended_at: datetime | None = None
    user_text: str
    assistant_text: str | None = None
    intent: str | None = None
    spans: list[Span] = Field(default_factory=list)
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    retrieval: RetrievalResult | None = None
    verification: VerificationRecord | None = None
    guardrails: list[GuardrailRecord] = Field(default_factory=list)
    fallbacks: list[FallbackRecord] = Field(default_factory=list)
    prompt: PromptTrace | None = None
    totals: TurnTotals = Field(default_factory=TurnTotals)


class SessionState(ContractModel):
    """Server-side memory for one conversation, shared by the chat and voice channels."""

    session_id: str
    created_at: datetime
    updated_at: datetime
    customer: CustomerContext | None = None
    history: list[Message] = Field(default_factory=list)  # model-facing, includes tool blocks
    transcript: list[DisplayMessage] = Field(default_factory=list)  # user-facing
    summary: str | None = None  # rolling summary of history trimmed out of the window
    pending_action: PendingAction | None = None
    tickets: list[Ticket] = Field(default_factory=list)
    turn_count: int = 0
    chaos: ChaosFlags = Field(default_factory=ChaosFlags)
    totals: SessionTotals = Field(default_factory=SessionTotals)
