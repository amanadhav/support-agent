"""Interfaces between backend modules.

Every module depends on these protocols, never on another module's concrete classes.
The composition root (app/container.py) is the only place that wires implementations.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

from .domain import (
    Channel,
    ChaosFlags,
    ContractModel,
    CustomerContext,
    LLMCallRecord,
    PendingAction,
    RetrievalResult,
    SessionState,
    Ticket,
    Tier,
    ToolError,
    Trace,
)
from .events import AgentEvent
from .llm import LLMRequest, LLMStreamEvent, ToolSpec

T = TypeVar("T", bound=BaseModel)


# --------------------------------------------------------------------------- LLM


@runtime_checkable
class LLMProvider(Protocol):
    """One upstream model API. No retries here: raise LLMError and let the gateway decide."""

    name: str

    def model_for(self, role: str) -> str: ...

    def stream(self, request: LLMRequest, *, model: str) -> AsyncIterator[LLMStreamEvent]:
        """Yield TextDelta / ToolUseStart / ToolUseComplete, then exactly one MessageEnd."""
        ...


@runtime_checkable
class LLMGateway(Protocol):
    """Resilient entry point used by the agent: timeouts, retries, circuit breaker, fallbacks."""

    def stream(
        self, request: LLMRequest, *, chaos: ChaosFlags | None = None
    ) -> AsyncIterator[LLMStreamEvent]:
        """Stream one model call.

        Yields AttemptFailed for every failed attempt, and ends with exactly one MessageEnd on
        success. Raises LLMUnavailable when retries and the fallback chain are exhausted.
        """
        ...

    async def structured(
        self, request: LLMRequest, schema: type[T], *, chaos: ChaosFlags | None = None
    ) -> tuple[T, LLMCallRecord]:
        """Non-streaming call that returns an instance of `schema`. Same resilience rules."""
        ...

    def describe(self) -> dict[str, Any]:
        """Provider chain, models, and pricing, for /api/config and the drawer."""
        ...


# --------------------------------------------------------------------------- retrieval


class RetrievalError(Exception):
    """The vector store or embedder is unavailable."""


@runtime_checkable
class Retriever(Protocol):
    async def search(
        self,
        query: str,
        *,
        tier: Tier | None = None,
        top_k: int | None = None,
        chaos: ChaosFlags | None = None,
    ) -> RetrievalResult:
        """Search support policies.

        tier=None searches every document. A tier restricts results to documents tagged
        "all" or that tier. Raises RetrievalError when the store is down.
        """
        ...

    async def health(self) -> dict[str, Any]: ...


# --------------------------------------------------------------------------- tools


ProgressFn = Callable[[str, float | None], Awaitable[None]]


async def _no_progress(message: str, pct: float | None = None) -> None:
    return None


@dataclass
class ToolContext:
    """Everything a tool may read or change while it runs."""

    session: SessionState
    turn_index: int
    channel: Channel = Channel.CHAT
    chaos: ChaosFlags = field(default_factory=ChaosFlags)
    retriever: Retriever | None = None
    progress: ProgressFn = _no_progress
    # Set when the customer pressed Confirm on the action card for this action id.
    confirmed_action_id: str | None = None


class ActionOutcome(ContractModel):
    action_id: str
    action: str
    status: Literal["executed", "cancelled", "failed", "expired"]
    receipt: dict[str, Any] | None = None
    message: str | None = None


class ToolResult(ContractModel):
    """Result of one tool execution.

    The registry applies side effects to ctx.session itself and also reports them here so
    the orchestrator can emit the matching events.
    """

    status: Literal["ok", "error", "denied", "needs_confirmation"]
    data: dict[str, Any] = Field(default_factory=dict)
    error: ToolError | None = None
    attempts: int = 1
    latency_ms: float = 0.0
    # side effects, already applied to the session by the registry
    customer: CustomerContext | None = None
    proposed_action: PendingAction | None = None
    action_outcome: ActionOutcome | None = None
    ticket: Ticket | None = None
    retrieval: RetrievalResult | None = None

    def to_model_content(self) -> str:
        """JSON string handed back to the model as the tool_result content."""
        body: dict[str, Any] = {"status": self.status, **self.data}
        if self.error is not None:
            body["error"] = self.error.model_dump()
        return json.dumps(body, default=str)


@runtime_checkable
class ToolRegistry(Protocol):
    def specs(self, session: SessionState) -> list[ToolSpec]:
        """Tool definitions offered to the model for this session."""
        ...

    async def execute(self, name: str, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Validate, gate, run (with retries), and never raise for tool-level failures."""
        ...


# --------------------------------------------------------------------------- sessions and traces


@runtime_checkable
class SessionStore(Protocol):
    async def create(self) -> SessionState: ...

    async def get(self, session_id: str) -> SessionState | None: ...

    async def get_or_create(self, session_id: str | None) -> tuple[SessionState, bool]:
        """Return (state, created)."""
        ...

    async def save(self, state: SessionState) -> None: ...

    async def delete(self, session_id: str) -> bool: ...

    def lock(self, session_id: str) -> AbstractAsyncContextManager[None]:
        """Serialises turns on one session so chat and voice cannot interleave."""
        ...


@runtime_checkable
class TraceStore(Protocol):
    async def add(self, trace: Trace) -> None: ...

    async def list_for_session(self, session_id: str) -> list[Trace]: ...

    async def get(self, turn_id: str) -> Trace | None: ...


# --------------------------------------------------------------------------- agent runner


class ActionDecision(ContractModel):
    """The customer pressed Confirm or Cancel on an action card."""

    action_id: str
    decision: Literal["confirm", "cancel"]


class TurnRequest(ContractModel):
    session_id: str | None = None
    text: str = Field(min_length=1, max_length=4000)
    channel: Channel = Channel.CHAT
    client_message_id: str | None = None
    action_decision: ActionDecision | None = None
    chaos: ChaosFlags | None = None  # overrides the session's chaos flags for this turn


@runtime_checkable
class AgentRunner(Protocol):
    def run_turn(self, request: TurnRequest) -> AsyncIterator[AgentEvent]:
        """Run one conversational turn and yield protocol events in contract order.

        Closing the iterator early counts as an interruption: the runner persists the
        partial reply marked interrupted and leaves the model-facing history valid.
        """
        ...

    async def interrupt(
        self, session_id: str, *, turn_id: str | None = None, heard_text: str | None = None
    ) -> bool:
        """Stop the running turn of a session. Returns False when nothing was running.

        heard_text is what the customer actually saw or heard before cutting in. When given,
        the stored assistant message is truncated to it.
        """
        ...
