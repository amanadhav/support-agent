from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.contracts.domain import (
    Channel,
    Confidence,
    ConfidenceBand,
    FallbackRecord,
    GuardrailRecord,
    LLMCallRecord,
    PromptTrace,
    RetrievalResult,
    ToolCallRecord,
    Usage,
    VerificationRecord,
)
from app.contracts.events import EVENT_ADAPTER, StepEvent
from app.observability import TraceBuilder

STARTED_AT = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


class FakeClock:
    """Monotonic milliseconds the test moves by hand. Starts at an arbitrary offset."""

    def __init__(self) -> None:
        self.ms = 5_000_000.0

    def __call__(self) -> float:
        return self.ms

    def advance(self, ms: float) -> None:
        self.ms += ms


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def builder(clock: FakeClock) -> TraceBuilder:
    return TraceBuilder(
        session_id="sess_1",
        turn_id="turn_1",
        channel=Channel.VOICE,
        user_text="Can I get a refund?",
        clock_ms=clock,
        now=lambda: STARTED_AT,
    )


def llm_call(call_id: str, *, tokens: tuple[int, int, int, int], cost: float) -> LLMCallRecord:
    input_tokens, output_tokens, cache_read, cache_write = tokens
    return LLMCallRecord(
        call_id=call_id,
        purpose="agent",
        provider="anthropic",
        model="claude-sonnet-5-5",
        status="ok",
        usage=Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
        ),
        cost_usd=cost,
    )


def tool_call(call_id: str) -> ToolCallRecord:
    return ToolCallRecord(call_id=call_id, name="get_subscription", status="ok")


def test_span_lifecycle_returns_the_step_events_to_emit(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    clock.advance(20)
    running = builder.start_span("intent", "intent", "Understanding the request")
    clock.advance(310)
    done = builder.finish_span("intent", detail="policy_question")

    assert running == StepEvent(
        turn_id="turn_1",
        step_id="intent",
        kind="intent",
        label="Understanding the request",
        status="running",
    )
    assert done == StepEvent(
        turn_id="turn_1",
        step_id="intent",
        kind="intent",
        label="Understanding the request",
        status="done",
        detail="policy_question",
        latency_ms=310.0,
    )
    for event in (running, done):
        assert EVENT_ADAPTER.validate_json(event.model_dump_json()) == event


def test_spans_in_the_trace_agree_with_the_last_step_event_of_each_step(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    emitted: list[StepEvent] = []
    emitted.append(builder.start_span("intent", "intent", "Understanding the request"))
    clock.advance(300)
    emitted.append(builder.finish_span("intent", detail="account_action"))
    emitted.append(builder.add_span("gate", "gate", "Checking confidence", detail="high"))
    emitted.append(builder.start_span("reason", "reasoning", "Planning next steps", detail="plan"))
    clock.advance(50)
    emitted.append(builder.start_span("tool:call_1", "tool", "get_subscription"))
    clock.advance(400)
    emitted.append(builder.finish_span("tool:call_1", "error", detail="UPSTREAM_TIMEOUT"))
    clock.advance(25)
    emitted.append(builder.add_span("verify", "verification", "Verifying", "skipped"))

    trace = builder.build("completed")

    last_event = {event.step_id: event for event in emitted}
    assert [span.span_id for span in trace.spans] == [f"span_{step_id}" for step_id in last_event]
    for span, event in zip(trace.spans, last_event.values(), strict=True):
        assert (span.kind, span.label, span.status, span.detail, span.latency_ms) == (
            event.kind,
            event.label,
            event.status,
            event.detail,
            event.latency_ms,
        )
    starts = {span.span_id: span.start_ms for span in trace.spans}
    assert starts == {
        "span_intent": 0.0,
        "span_gate": 300.0,
        "span_reason": 300.0,
        "span_tool:call_1": 350.0,
        "span_verify": 775.0,
    }
    assert {span.span_id: span.status for span in trace.spans}["span_reason"] == "running"


def test_finish_keeps_the_detail_given_at_start_unless_replaced(builder: TraceBuilder) -> None:
    builder.start_span("retrieve", "retrieval", "Searching", detail="hybrid")
    builder.start_span("reason", "reasoning", "Writing", detail="first draft")

    assert builder.finish_span("retrieve").detail == "hybrid"
    assert builder.finish_span("reason", detail="regenerated").detail == "regenerated"


def test_add_span_backdates_the_start_by_its_latency(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    clock.advance(100)
    event = builder.add_span("tool:call_1", "tool", "get_subscription", latency_ms=40)
    early = builder.add_span("gate", "gate", "Checking scope", latency_ms=500)

    spans = {span.span_id: span for span in builder.build("completed").spans}
    assert event.latency_ms == 40
    assert spans["span_tool:call_1"].start_ms == 60.0
    assert early.latency_ms == 500 and spans["span_gate"].start_ms == 0.0


def test_finish_open_spans_closes_running_steps_in_start_order(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    builder.start_span("intent", "intent", "Understanding")
    builder.finish_span("intent")
    builder.start_span("reason", "reasoning", "Writing")
    clock.advance(120)
    builder.start_span("tool:call_1", "tool", "get_subscription")
    clock.advance(30)

    closed = builder.finish_open_spans("skipped", detail="interrupted")

    assert [(e.step_id, e.status, e.detail, e.latency_ms) for e in closed] == [
        ("reason", "skipped", "interrupted", 150.0),
        ("tool:call_1", "skipped", "interrupted", 30.0),
    ]
    assert builder.finish_open_spans("skipped") == []
    assert all(span.status != "running" for span in builder.build("interrupted").spans)


def test_step_ids_are_unique_within_a_turn(builder: TraceBuilder) -> None:
    builder.start_span("intent", "intent", "Understanding")

    with pytest.raises(ValueError, match="already exists"):
        builder.start_span("intent", "intent", "Understanding")
    with pytest.raises(ValueError, match="already exists"):
        builder.add_span("intent", "intent", "Understanding")


def test_finishing_an_unknown_or_finished_step_is_an_error(builder: TraceBuilder) -> None:
    with pytest.raises(KeyError, match="never started"):
        builder.finish_span("verify")

    builder.start_span("verify", "verification", "Verifying")
    builder.finish_span("verify")
    with pytest.raises(ValueError, match="already finished"):
        builder.finish_span("verify")


def test_totals_are_computed_from_the_recorded_calls(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    builder.record_llm_call(llm_call("call_1", tokens=(400, 40, 1800, 0), cost=0.0004))
    clock.advance(420)
    builder.mark_first_token()
    clock.advance(200)
    builder.mark_first_token()  # a later delta must not move the first-token mark
    builder.record_llm_call(llm_call("call_2", tokens=(2600, 70, 1800, 300), cost=0.0061))
    builder.record_llm_call(llm_call("call_3", tokens=(900, 40, 0, 0), cost=0.0006))
    builder.record_tool_call(tool_call("call_t1"))
    builder.record_tool_call(tool_call("call_t2"))
    clock.advance(1640.5)

    trace = builder.build("completed", assistant_text="Yes [1].")

    assert trace.totals.model_dump() == {
        "latency_ms": 2260.5,
        "ttft_ms": 420.0,
        "input_tokens": 3900,
        "output_tokens": 150,
        "cache_read_tokens": 3600,
        "cache_write_tokens": 300,
        "cost_usd": 0.0071,
        "llm_calls": 3,
        "tool_calls": 2,
    }
    assert [call.call_id for call in trace.llm_calls] == ["call_1", "call_2", "call_3"]
    assert [call.call_id for call in trace.tool_calls] == ["call_t1", "call_t2"]


def test_turn_without_calls_or_text_has_empty_totals(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    clock.advance(12)

    totals = builder.build("failed").totals

    assert totals.ttft_ms is None
    assert (totals.llm_calls, totals.tool_calls, totals.cost_usd) == (0, 0, 0.0)
    assert totals.latency_ms == 12.0


def test_build_carries_identity_timing_and_every_recorded_part(
    builder: TraceBuilder, clock: FakeClock
) -> None:
    retrieval = RetrievalResult(
        query="refund window",
        strategy="hybrid-rrf",
        confidence=Confidence(
            band=ConfidenceBand.HIGH, score=0.8, high_threshold=0.66, low_threshold=0.57
        ),
    )
    verification = VerificationRecord(verdict="grounded")
    guardrail = GuardrailRecord(kind="low_confidence", outcome="escalated", detail="score 0.4")
    fallback = FallbackRecord(reason="timeout", from_target="anthropic/a", to_target="retry")
    prompt = PromptTrace(system="You are Nimbus Assist.", tools=["verify_identity"])
    builder.set_intent("policy_question")
    builder.set_retrieval(retrieval)
    builder.set_verification(verification)
    builder.add_guardrail(guardrail)
    builder.add_fallback(fallback)
    builder.set_prompt(prompt)
    clock.advance(1500)

    trace = builder.build("escalated", assistant_text="I opened a ticket.")

    assert (trace.turn_id, trace.session_id, trace.channel) == ("turn_1", "sess_1", Channel.VOICE)
    assert trace.status == "escalated"
    assert trace.user_text == "Can I get a refund?"
    assert trace.assistant_text == "I opened a ticket."
    assert trace.started_at == STARTED_AT
    assert trace.ended_at == STARTED_AT + timedelta(milliseconds=1500)
    assert trace.intent == "policy_question"
    assert trace.retrieval == retrieval and trace.verification == verification
    assert trace.guardrails == [guardrail] and trace.fallbacks == [fallback]
    assert trace.prompt == prompt


def test_built_trace_is_a_snapshot(builder: TraceBuilder, clock: FakeClock) -> None:
    builder.start_span("reason", "reasoning", "Writing")
    first = builder.build("interrupted")

    clock.advance(10)
    builder.finish_span("reason")
    builder.record_tool_call(tool_call("call_t1"))

    assert first.spans[0].status == "running" and first.spans[0].latency_ms is None
    assert first.tool_calls == []
    assert builder.build("completed").spans[0].status == "done"
