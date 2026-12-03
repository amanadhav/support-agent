"""Per-turn trace collector.

The runner creates one `TraceBuilder` per turn and reports everything through it. Spans
are the single source of truth for the live step timeline: `start_span`, `finish_span`,
`add_span`, and `finish_open_spans` return the `StepEvent` objects to emit, so what the
client saw while the turn ran and what the trace says afterwards cannot disagree.

Offsets and latencies are milliseconds from the start of the turn on a monotonic clock.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

from app.contracts.domain import (
    Channel,
    FallbackRecord,
    GuardrailRecord,
    LLMCallRecord,
    PromptTrace,
    RetrievalResult,
    Span,
    StepKind,
    ToolCallRecord,
    Trace,
    TurnStatus,
    VerificationRecord,
)
from app.contracts.events import StepEvent
from app.core.clock import monotonic_ms, utc_now

from .totals import compute_turn_totals

FinalStepStatus = Literal["done", "error", "skipped"]
_MS_DECIMALS = 3


class TraceBuilder:
    def __init__(
        self,
        *,
        session_id: str,
        turn_id: str,
        channel: Channel,
        user_text: str,
        clock_ms: Callable[[], float] = monotonic_ms,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self.session_id = session_id
        self.turn_id = turn_id
        self.channel = channel
        self.user_text = user_text
        self._clock_ms = clock_ms
        self._origin_ms = clock_ms()
        self._started_at = now()
        self._spans: dict[str, Span] = {}  # keyed by step id, in start order
        self._llm_calls: list[LLMCallRecord] = []
        self._tool_calls: list[ToolCallRecord] = []
        self._guardrails: list[GuardrailRecord] = []
        self._fallbacks: list[FallbackRecord] = []
        self._intent: str | None = None
        self._retrieval: RetrievalResult | None = None
        self._verification: VerificationRecord | None = None
        self._prompt: PromptTrace | None = None
        self._first_token_ms: float | None = None

    def elapsed_ms(self) -> float:
        """Milliseconds since the turn started."""
        return round(self._clock_ms() - self._origin_ms, _MS_DECIMALS)

    # ------------------------------------------------------------------ spans and steps

    def start_span(
        self, step_id: str, kind: StepKind, label: str, *, detail: str | None = None
    ) -> StepEvent:
        """Open a step. Returns the `running` event to emit."""
        return self._open(step_id, kind, label, "running", detail, self.elapsed_ms(), None)

    def finish_span(
        self, step_id: str, status: FinalStepStatus = "done", *, detail: str | None = None
    ) -> StepEvent:
        """Close a running step. `detail` replaces the one given at start when provided."""
        span = self._spans.get(step_id)
        if span is None:
            raise KeyError(f"step {step_id!r} was never started")
        if span.status != "running":
            raise ValueError(f"step {step_id!r} already finished as {span.status}")
        span.status = status
        span.latency_ms = round(self.elapsed_ms() - span.start_ms, _MS_DECIMALS)
        if detail is not None:
            span.detail = detail
        return self._step_event(step_id, span)

    def add_span(
        self,
        step_id: str,
        kind: StepKind,
        label: str,
        status: FinalStepStatus = "done",
        *,
        detail: str | None = None,
        latency_ms: float = 0.0,
    ) -> StepEvent:
        """Record a step that is already over, for example a gate decision or a skip."""
        start_ms = max(0.0, round(self.elapsed_ms() - latency_ms, _MS_DECIMALS))
        return self._open(step_id, kind, label, status, detail, start_ms, latency_ms)

    def finish_open_spans(
        self, status: FinalStepStatus, *, detail: str | None = None
    ) -> list[StepEvent]:
        """Close every step that is still running, in start order.

        Call this before `build` when a turn ends early (interruption, failure) and emit
        the returned events, so no step is left spinning in the UI or the trace.
        """
        running = [step_id for step_id, span in self._spans.items() if span.status == "running"]
        return [self.finish_span(step_id, status, detail=detail) for step_id in running]

    def _open(
        self,
        step_id: str,
        kind: StepKind,
        label: str,
        status: Literal["running", "done", "error", "skipped"],
        detail: str | None,
        start_ms: float,
        latency_ms: float | None,
    ) -> StepEvent:
        if step_id in self._spans:
            raise ValueError(f"step {step_id!r} already exists: step ids are unique in a turn")
        span = Span(
            span_id=f"span_{step_id}",
            kind=kind,
            label=label,
            status=status,
            start_ms=start_ms,
            latency_ms=latency_ms,
            detail=detail,
        )
        self._spans[step_id] = span
        return self._step_event(step_id, span)

    def _step_event(self, step_id: str, span: Span) -> StepEvent:
        return StepEvent(
            turn_id=self.turn_id,
            step_id=step_id,
            kind=span.kind,
            label=span.label,
            status=span.status,
            detail=span.detail,
            latency_ms=span.latency_ms,
        )

    # ------------------------------------------------------------------ records

    def record_llm_call(self, record: LLMCallRecord) -> None:
        self._llm_calls.append(record)

    def record_tool_call(self, record: ToolCallRecord) -> None:
        self._tool_calls.append(record)

    def add_guardrail(self, record: GuardrailRecord) -> None:
        self._guardrails.append(record)

    def add_fallback(self, record: FallbackRecord) -> None:
        self._fallbacks.append(record)

    def set_intent(self, intent: str) -> None:
        self._intent = intent

    def set_retrieval(self, result: RetrievalResult) -> None:
        self._retrieval = result

    def set_verification(self, record: VerificationRecord) -> None:
        self._verification = record

    def set_prompt(self, prompt: PromptTrace) -> None:
        self._prompt = prompt

    def mark_first_token(self) -> None:
        """Note when the first assistant text reached the client. Later calls are ignored."""
        if self._first_token_ms is None:
            self._first_token_ms = self.elapsed_ms()

    # ------------------------------------------------------------------ result

    def build(self, status: TurnStatus, *, assistant_text: str | None = None) -> Trace:
        """Snapshot the turn as a `Trace`. Totals are computed from the recorded calls."""
        latency_ms = self.elapsed_ms()
        return Trace(
            turn_id=self.turn_id,
            session_id=self.session_id,
            channel=self.channel,
            status=status,
            started_at=self._started_at,
            ended_at=self._started_at + timedelta(milliseconds=latency_ms),
            user_text=self.user_text,
            assistant_text=assistant_text,
            intent=self._intent,
            spans=[span.model_copy() for span in self._spans.values()],
            llm_calls=list(self._llm_calls),
            tool_calls=list(self._tool_calls),
            retrieval=self._retrieval,
            verification=self._verification,
            guardrails=list(self._guardrails),
            fallbacks=list(self._fallbacks),
            prompt=self._prompt,
            totals=compute_turn_totals(
                self._llm_calls,
                self._tool_calls,
                latency_ms=latency_ms,
                ttft_ms=self._first_token_ms,
            ),
        )
