"""Small fakes of the module protocols and a contract checker for agent event streams."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any, TypeVar

import pytest
from pydantic import BaseModel

from app.agent import AgentOrchestrator, AgentSettings, classify_by_keywords
from app.contracts.domain import (
    ChaosFlags,
    Confidence,
    ConfidenceBand,
    CustomerContext,
    LLMCallRecord,
    Message,
    PendingAction,
    RetrievalResult,
    RetrievedChunk,
    SessionState,
    TextBlock,
    Ticket,
    Tier,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
    VerificationLevel,
)
from app.contracts.events import (
    EVENT_ADAPTER,
    AgentEvent,
    MessageCompleted,
    MessageDelta,
    StepEvent,
    TraceEvent,
    TurnCompleted,
)
from app.contracts.interfaces import (
    ActionOutcome,
    ToolContext,
    ToolResult,
    TurnRequest,
)
from app.contracts.llm import (
    LLMRequest,
    LLMStreamEvent,
    MessageEnd,
    TextDelta,
    ToolSpec,
    ToolUseComplete,
    ToolUseStart,
)
from app.core.clock import utc_now
from app.observability import InMemoryTraceStore
from app.sessions import InMemorySessionStore

T = TypeVar("T", bound=BaseModel)

# --------------------------------------------------------------------------- LLM


def llm_record(purpose: str = "agent", model: str = "fake-agent") -> LLMCallRecord:
    return LLMCallRecord(
        call_id="",  # the real gateway fills it, the runner must cope when it does not
        purpose=purpose,
        provider="fake",
        model=model,
        status="ok",
        usage=Usage(input_tokens=120, output_tokens=30),
        cost_usd=0.001,
        stop_reason="end_turn",
    )


def answer(text: str, *, chunk: int = 12) -> list[LLMStreamEvent]:
    """A streamed text answer that ends the loop."""
    events: list[LLMStreamEvent] = [
        TextDelta(text=text[i : i + chunk]) for i in range(0, len(text), chunk)
    ]
    events.append(
        MessageEnd(stop_reason="end_turn", content=[TextBlock(text=text)], record=llm_record())
    )
    return events


def tool_calls(*calls: tuple[str, str, dict[str, Any]], text: str = "") -> list[LLMStreamEvent]:
    """A model turn that calls tools: each call is (id, name, input)."""
    events: list[LLMStreamEvent] = [TextDelta(text=text)] if text else []
    content: list[Any] = [TextBlock(text=text)] if text else []
    for call_id, name, tool_input in calls:
        block = ToolUseBlock(id=call_id, name=name, input=tool_input)
        events += [ToolUseStart(id=call_id, name=name), ToolUseComplete(block=block)]
        content.append(block)
    record = llm_record().model_copy(update={"stop_reason": "tool_use"})
    events.append(MessageEnd(stop_reason="tool_use", content=content, record=record))
    return events


class Hang:
    """Script item: the stream stalls here until it is cancelled."""


Script = Sequence[LLMStreamEvent | Hang | BaseException] | BaseException


class ScriptedGateway:
    """LLMGateway fake. Agent streams and structured answers are played back in order."""

    def __init__(
        self,
        agent: Sequence[Script] = (),
        *,
        intent: Sequence[dict[str, Any] | BaseException] = (),
        verify: Sequence[dict[str, Any] | BaseException] = (),
    ) -> None:
        self.agent = list(agent)
        self.structured_scripts: dict[str, list[dict[str, Any] | BaseException]] = {
            "intent": list(intent),
            "verify": list(verify),
        }
        self.requests: list[LLMRequest] = []
        self.structured_requests: list[LLMRequest] = []
        self.chaos_seen: list[ChaosFlags | None] = []
        self.open_streams = 0

    async def stream(
        self, request: LLMRequest, *, chaos: ChaosFlags | None = None
    ) -> AsyncIterator[LLMStreamEvent]:
        self.requests.append(request)
        self.chaos_seen.append(chaos)
        if not self.agent:
            raise AssertionError("the agent model was called more often than scripted")
        script = self.agent.pop(0)
        if isinstance(script, BaseException):
            raise script
        self.open_streams += 1
        try:
            for item in script:
                await asyncio.sleep(0)
                if isinstance(item, Hang):
                    await asyncio.Event().wait()
                elif isinstance(item, BaseException):
                    raise item
                else:
                    yield item
        finally:
            self.open_streams -= 1

    async def structured(
        self, request: LLMRequest, schema: type[T], *, chaos: ChaosFlags | None = None
    ) -> tuple[T, LLMCallRecord]:
        self.structured_requests.append(request)
        self.chaos_seen.append(chaos)
        queue = self.structured_scripts[request.purpose]
        if queue:
            item = queue.pop(0)
        elif request.purpose == "intent":
            text = request.messages[-1].content[0].text  # type: ignore[union-attr]
            item = classify_by_keywords(text.rpartition("Customer message:")[2]).model_dump()
        else:
            item = {"verdict": "grounded", "unsupported_claims": []}
        if isinstance(item, BaseException):
            raise item
        return schema.model_validate(item), llm_record(request.purpose, "fake-fast")

    def describe(self) -> dict[str, Any]:
        return {"mock": False, "provider": "fake"}


def intent(category: str, query: str = "refund policy") -> dict[str, Any]:
    return {"category": category, "search_query": query, "reason": f"looks like {category}"}


# --------------------------------------------------------------------------- retrieval


def chunk(n: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"chunk_{n}",
        doc_id=f"doc_{n}",
        title=f"Policy {n}",
        section=f"Section {n}",
        tier="all",
        text=text,
        rank=n,
        score=1.0 / n,
        dense_score=0.8,
    )


PASSAGES = [
    chunk(1, "Pro and Enterprise charges can be refunded in full within 30 days. " * 3),
    chunk(2, "Duplicate charges are reversed to the original payment method."),
]


def retrieval(band: str = "high", hits: Sequence[RetrievedChunk] = PASSAGES) -> RetrievalResult:
    score = {"high": 0.8, "medium": 0.6, "low": 0.3}[band]
    return RetrievalResult(
        query="refund policy",
        strategy="hybrid-rrf",
        hits=list(hits),
        confidence=Confidence(
            band=ConfidenceBand(band), score=score, high_threshold=0.66, low_threshold=0.5
        ),
        latency_ms=5.0,
    )


class FakeRetriever:
    def __init__(self, result: RetrievalResult | BaseException | None = None) -> None:
        self.result = result if result is not None else retrieval()
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        query: str,
        *,
        tier: Tier | None = None,
        top_k: int | None = None,
        chaos: ChaosFlags | None = None,
    ) -> RetrievalResult:
        self.calls.append({"query": query, "tier": tier, "chaos": chaos})
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    async def health(self) -> dict[str, Any]:
        return {"status": "ok"}


# --------------------------------------------------------------------------- tools

CUSTOMER = CustomerContext(
    customer_id="cus_bob",
    name="Bob Tran",
    email="bob@startup.example",
    tier=Tier.PRO,
    verification=VerificationLevel.PIN,
)

Handler = Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]


async def verify_identity(tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
    await ctx.progress("Checking the account", 0.5)
    ctx.session.customer = CUSTOMER
    return ToolResult(
        status="ok",
        data={"customer_id": CUSTOMER.customer_id, "email": CUSTOMER.email},
        customer=CUSTOMER,
    )


async def execute_action(tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
    session = ctx.session
    pending = session.pending_action
    if pending is not None and (
        ctx.confirmed_action_id == pending.action_id or ctx.turn_index > pending.proposed_turn
    ):
        session.pending_action = None
        outcome = ActionOutcome(
            action_id=pending.action_id,
            action=pending.action,
            status="executed",
            receipt={"refund_id": "re_1"},
        )
        return ToolResult(status="ok", data={"executed": True}, action_outcome=outcome)
    action = proposed_action(ctx.turn_index)
    session.pending_action = action
    return ToolResult(
        status="needs_confirmation",
        data={"action_id": action.action_id, "summary": action.summary},
        proposed_action=action,
    )


async def escalate_to_human(tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
    ticket = Ticket(
        ticket_id="TCK-1001",
        reason=tool_input["reason"],
        summary=tool_input["summary"],
        created_at=utc_now(),
    )
    ctx.session.tickets.append(ticket)
    return ToolResult(status="ok", data={"ticket_id": ticket.ticket_id}, ticket=ticket)


def proposed_action(turn_index: int) -> PendingAction:
    now = utc_now()
    return PendingAction(
        action_id="act_1",
        action="issue_refund",
        params={"charge_id": "ch_2"},
        summary="Refund the duplicate charge of $20.00",
        proposed_turn=turn_index,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )


class FakeRegistry:
    def __init__(self, handlers: dict[str, Handler] | None = None) -> None:
        self.handlers: dict[str, Handler] = {
            "verify_identity": verify_identity,
            "execute_action": execute_action,
            "escalate_to_human": escalate_to_human,
            **(handlers or {}),
        }
        self.calls: list[tuple[str, dict[str, Any], ToolContext]] = []
        self.cancelled = 0

    def specs(self, session: SessionState) -> list[ToolSpec]:
        return [
            ToolSpec(name=name, description=f"{name} tool", input_schema={"type": "object"})
            for name in self.handlers
        ]

    async def execute(self, name: str, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append((name, tool_input, ctx))
        return await self.handlers[name](tool_input, ctx)

    def cancel_pending(self, session: SessionState) -> ActionOutcome | None:
        self.cancelled += 1
        pending = session.pending_action
        if pending is None:
            return None
        session.pending_action = None
        return ActionOutcome(action_id=pending.action_id, action=pending.action, status="cancelled")


# --------------------------------------------------------------------------- harness


class Harness:
    def __init__(
        self,
        gateway: ScriptedGateway,
        retriever: FakeRetriever | None = None,
        tools: FakeRegistry | None = None,
        settings: AgentSettings | None = None,
    ) -> None:
        self.gateway = gateway
        self.retriever = retriever or FakeRetriever()
        self.tools = tools or FakeRegistry()
        self.sessions = InMemorySessionStore(ttl_seconds=3600)
        self.traces = InMemoryTraceStore()
        self.runner = AgentOrchestrator(
            llm=gateway,
            retriever=self.retriever,
            tools=self.tools,
            session_store=self.sessions,
            trace_store=self.traces,
            settings=settings or AgentSettings(_env_file=None, passage_preview_chars=60),
        )

    async def run(self, text: str, **fields: Any) -> list[AgentEvent]:
        request = TurnRequest(text=text, **fields)
        return [event async for event in self.runner.run_turn(request)]

    async def session(self, session_id: str) -> SessionState:
        state = await self.sessions.get(session_id)
        assert state is not None
        return state


@pytest.fixture
def make_harness() -> Callable[..., Harness]:
    return Harness


# --------------------------------------------------------------------------- contract checks


def assert_contract(events: Sequence[AgentEvent]) -> MessageCompleted:
    """The ordering rules of docs/CONTRACT.md. Returns the completed message."""
    for event in events:
        EVENT_ADAPTER.validate_python(event.model_dump(mode="json"))
    types = [event.type for event in events]
    assert types[0] == "session"
    assert types[1] == "turn.started"
    assert types[-2:] == ["trace", "turn.completed"]
    assert types.count("message.completed") == 1
    assert types.count("turn.completed") == 1
    assert types.count("trace") == 1
    assert types.index("message.completed") < types.index("trace")
    assert "error" not in types

    turn_id = events[1].turn_id
    assert turn_id is not None
    assert all(event.turn_id == turn_id for event in events[1:])

    completed = next(e for e in events if isinstance(e, MessageCompleted))
    streamed = ""
    for event in events:
        if isinstance(event, MessageDelta):
            assert event.message_id == completed.message.id
            streamed = event.text if event.reset else streamed + event.text
    if completed.message.interrupted:
        assert streamed.startswith(completed.message.text)
    else:
        assert streamed == completed.message.text
        assert streamed, "canned and degraded replies are streamed too"

    last_status: dict[str, str] = {}
    for event in events:
        if isinstance(event, StepEvent):
            last_status[event.step_id] = event.status
    assert "running" not in last_status.values(), last_status

    trace = next(e for e in events if isinstance(e, TraceEvent)).trace
    outcome = events[-1]
    assert isinstance(outcome, TurnCompleted)
    assert outcome.status == trace.status
    assert outcome.totals == trace.totals
    assert {span.span_id.removeprefix("span_"): span.status for span in trace.spans} == last_status
    return completed


def of_type(events: Sequence[AgentEvent], kind: type[Any]) -> list[Any]:
    return [event for event in events if isinstance(event, kind)]


def assert_history_valid(history: Sequence[Message]) -> None:
    """Every tool_use is answered in the next message and every result has its call."""
    for index, message in enumerate(history):
        calls = {b.id for b in message.content if isinstance(b, ToolUseBlock)}
        if calls:
            assert message.role == "assistant"
            following = history[index + 1] if index + 1 < len(history) else None
            assert following is not None and following.role == "user", "dangling tool_use"
            answered = {b.tool_use_id for b in following.content if isinstance(b, ToolResultBlock)}
            assert calls <= answered, "dangling tool_use"
        results = {b.tool_use_id for b in message.content if isinstance(b, ToolResultBlock)}
        if results:
            previous = history[index - 1]
            asked = {b.id for b in previous.content if isinstance(b, ToolUseBlock)}
            assert results <= asked, "tool_result without its call"
