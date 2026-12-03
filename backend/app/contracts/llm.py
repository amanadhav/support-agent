"""Provider-neutral LLM contract: requests, stream events, and errors."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Field

from .domain import ContentBlock, ContractModel, LLMCallRecord, Message, ToolUseBlock

ModelRole = Literal["agent", "fast"]
StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "stop_sequence"]


class ToolSpec(ContractModel):
    name: str
    description: str
    input_schema: dict[str, Any]  # JSON Schema object


class LLMRequest(ContractModel):
    role: ModelRole = "agent"  # which configured model tier answers
    purpose: str = "agent"  # trace label: intent | agent | verify | summary
    system: str  # stable system prompt: adapters place it in the cacheable prefix
    context: str | None = None  # volatile per-turn context, placed after the cacheable prefix
    messages: list[Message]
    tools: list[ToolSpec] = Field(default_factory=list)
    tool_choice: Literal["auto", "none", "any"] = "auto"
    max_tokens: int = 1024
    temperature: float | None = None
    response_schema: dict[str, Any] | None = None  # JSON Schema for structured output calls


# --------------------------------------------------------------------------- stream events


class TextDelta(ContractModel):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolUseStart(ContractModel):
    """The model committed to a tool call. Input is still streaming."""

    type: Literal["tool_use_start"] = "tool_use_start"
    id: str
    name: str


class ToolUseComplete(ContractModel):
    type: Literal["tool_use"] = "tool_use"
    block: ToolUseBlock


class AttemptFailed(ContractModel):
    """One attempt failed. The gateway is retrying or falling back, or is about to give up."""

    type: Literal["attempt_failed"] = "attempt_failed"
    provider: str
    model: str
    attempt: int
    error_kind: str  # an LLMErrorKind value
    message: str
    will_retry: bool = False
    retry_in_ms: float | None = None
    fallback_to: str | None = None  # "provider/model" tried next, when falling back
    emitted_text: bool = False  # true: text deltas from this attempt must be discarded


class MessageEnd(ContractModel):
    """Last event of a successful call."""

    type: Literal["message_end"] = "message_end"
    stop_reason: StopReason
    content: list[ContentBlock]  # full assistant content, ready to append to history
    record: LLMCallRecord


LLMStreamEvent = Annotated[
    TextDelta | ToolUseStart | ToolUseComplete | AttemptFailed | MessageEnd,
    Field(discriminator="type"),
]


# --------------------------------------------------------------------------- errors


class LLMErrorKind(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    OVERLOADED = "overloaded"
    SERVER_ERROR = "server_error"
    CONNECTION = "connection"
    AUTH = "auth"
    BAD_REQUEST = "bad_request"
    REFUSAL = "refusal"
    TRUNCATED = "truncated"
    CIRCUIT_OPEN = "circuit_open"


RETRYABLE_KINDS = frozenset(
    {
        LLMErrorKind.TIMEOUT,
        LLMErrorKind.RATE_LIMIT,
        LLMErrorKind.OVERLOADED,
        LLMErrorKind.SERVER_ERROR,
        LLMErrorKind.CONNECTION,
    }
)


class LLMError(Exception):
    """A single provider attempt failed. Raised by provider adapters, handled by the gateway."""

    def __init__(
        self,
        kind: LLMErrorKind,
        message: str,
        *,
        provider: str = "",
        model: str = "",
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.provider = provider
        self.model = model
        self.retry_after_s = retry_after_s

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS


class LLMUnavailable(Exception):
    """Every retry and every fallback target is exhausted. Callers switch to degraded mode."""

    def __init__(self, message: str, *, attempts: list[AttemptFailed] | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []

    @property
    def last_kind(self) -> str | None:
        return self.attempts[-1].error_kind if self.attempts else None
