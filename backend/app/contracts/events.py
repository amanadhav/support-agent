"""Server to client event protocol.

The same event objects travel over SSE (chat) and over the voice WebSocket as JSON text
frames. See docs/CONTRACT.md for ordering guarantees.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter

from .domain import (
    Channel,
    ContractModel,
    CustomerContext,
    DisplayMessage,
    FallbackRecord,
    GuardrailRecord,
    LLMCallRecord,
    PendingAction,
    RetrievalResult,
    StepKind,
    StepStatus,
    Ticket,
    ToolCallRecord,
    Trace,
    TurnStatus,
    TurnTotals,
    VerificationRecord,
)


class EventBase(ContractModel):
    seq: int = 0  # increases by one per event within a stream, stamped by the transport
    ts: float = 0.0  # unix epoch milliseconds, stamped by the transport
    turn_id: str | None = None


class SessionEvent(EventBase):
    """First event of every stream."""

    type: Literal["session"] = "session"
    session_id: str
    channel: Channel
    customer: CustomerContext | None = None
    resumed: bool = False  # true when the session already had history


class TurnStarted(EventBase):
    type: Literal["turn.started"] = "turn.started"
    channel: Channel
    user_message: DisplayMessage


class StepEvent(EventBase):
    """Live status of one pipeline step. Re-emitted with the same step_id as it progresses."""

    type: Literal["step"] = "step"
    step_id: str
    kind: StepKind
    label: str
    status: StepStatus
    detail: str | None = None
    latency_ms: float | None = None


class RetrievalEvent(EventBase):
    type: Literal["retrieval"] = "retrieval"
    result: RetrievalResult  # hit text is trimmed to a preview by the emitter


class ToolStarted(EventBase):
    type: Literal["tool.started"] = "tool.started"
    call_id: str
    name: str
    input: dict[str, Any] = Field(default_factory=dict)  # PII-redacted
    attempt: int = 1


class ToolProgress(EventBase):
    type: Literal["tool.progress"] = "tool.progress"
    call_id: str
    name: str
    message: str
    pct: float | None = None  # 0..1 when the tool can estimate progress


class ToolFinished(EventBase):
    type: Literal["tool.finished"] = "tool.finished"
    record: ToolCallRecord


class CustomerUpdated(EventBase):
    """Identity, tier, or contract knowledge changed. Drives the header badge."""

    type: Literal["customer.updated"] = "customer.updated"
    customer: CustomerContext | None = None


class MessageDelta(EventBase):
    type: Literal["message.delta"] = "message.delta"
    message_id: str
    text: str
    reset: bool = False  # true: discard text received so far for this message, then apply


class MessageCompleted(EventBase):
    """Exactly one per turn. Carries the final text, even for canned or fallback replies."""

    type: Literal["message.completed"] = "message.completed"
    message: DisplayMessage


class ActionProposed(EventBase):
    type: Literal["action.proposed"] = "action.proposed"
    action: PendingAction


class ActionResult(EventBase):
    type: Literal["action.result"] = "action.result"
    action_id: str
    action: str
    status: Literal["executed", "cancelled", "failed", "expired"]
    receipt: dict[str, Any] | None = None
    message: str | None = None


class EscalationEvent(EventBase):
    type: Literal["escalation"] = "escalation"
    ticket: Ticket


class GuardrailEvent(EventBase):
    type: Literal["guardrail"] = "guardrail"
    record: GuardrailRecord


class VerificationEvent(EventBase):
    type: Literal["verification"] = "verification"
    record: VerificationRecord


class LLMCallEvent(EventBase):
    type: Literal["llm.call"] = "llm.call"
    record: LLMCallRecord


class FallbackEvent(EventBase):
    type: Literal["fallback"] = "fallback"
    record: FallbackRecord


class TraceEvent(EventBase):
    type: Literal["trace"] = "trace"
    trace: Trace


class TurnCompleted(EventBase):
    """Always the last event of a turn, emitted exactly once, also on failure or interruption."""

    type: Literal["turn.completed"] = "turn.completed"
    status: TurnStatus
    totals: TurnTotals


class ErrorEvent(EventBase):
    """The request could not be processed at all (bad input, session busy, internal error)."""

    type: Literal["error"] = "error"
    code: str
    message: str
    retryable: bool = False


class Heartbeat(EventBase):
    type: Literal["heartbeat"] = "heartbeat"


# ----------------------------------------------------------------- voice, server to client


class VoiceReady(EventBase):
    type: Literal["voice.ready"] = "voice.ready"
    engine: Literal["browser", "server"]
    stt: str | None = None  # provider name when engine is "server"
    tts: str | None = None
    input_sample_rate: int | None = None  # expected PCM16 mono rate for client audio frames
    output_sample_rate: int | None = None  # PCM16 mono rate of server audio frames


class TranscriptEvent(EventBase):
    """Live speech to text result for the customer's speech (server engine only)."""

    type: Literal["transcript"] = "transcript"
    utterance_id: str
    text: str
    final: bool


class VoiceState(EventBase):
    type: Literal["voice.state"] = "voice.state"
    state: Literal["idle", "listening", "thinking", "speaking"]


class TtsAudioStart(EventBase):
    """Binary frames that follow, until tts.audio.end, are PCM16 audio for this utterance."""

    type: Literal["tts.audio.start"] = "tts.audio.start"
    utterance_id: str
    text: str
    sample_rate: int


class TtsAudioEnd(EventBase):
    type: Literal["tts.audio.end"] = "tts.audio.end"
    utterance_id: str
    cancelled: bool = False


AgentEvent = Annotated[
    SessionEvent
    | TurnStarted
    | StepEvent
    | RetrievalEvent
    | ToolStarted
    | ToolProgress
    | ToolFinished
    | CustomerUpdated
    | MessageDelta
    | MessageCompleted
    | ActionProposed
    | ActionResult
    | EscalationEvent
    | GuardrailEvent
    | VerificationEvent
    | LLMCallEvent
    | FallbackEvent
    | TraceEvent
    | TurnCompleted
    | ErrorEvent
    | Heartbeat
    | VoiceReady
    | TranscriptEvent
    | VoiceState
    | TtsAudioStart
    | TtsAudioEnd,
    Field(discriminator="type"),
]

EVENT_ADAPTER: TypeAdapter[AgentEvent] = TypeAdapter(AgentEvent)


# ----------------------------------------------------------------- voice, client to server


class VoiceHello(ContractModel):
    """First client frame on the voice WebSocket."""

    type: Literal["hello"] = "hello"
    session_id: str | None = None
    engine: Literal["browser", "server"] = "browser"
    sample_rate: int | None = None  # PCM16 mono rate of the binary frames the client will send


class VoiceUserTranscript(ContractModel):
    """Browser engine: speech recognised on the device. A final transcript starts a turn."""

    type: Literal["user.transcript"] = "user.transcript"
    text: str
    final: bool = True


class VoiceInterrupt(ContractModel):
    """Barge-in or stop. heard_text is what was actually spoken before the customer cut in."""

    type: Literal["interrupt"] = "interrupt"
    reason: Literal["barge_in", "user_stop"] = "barge_in"
    heard_text: str | None = None


class VoicePing(ContractModel):
    type: Literal["ping"] = "ping"


VoiceClientMessage = Annotated[
    VoiceHello | VoiceUserTranscript | VoiceInterrupt | VoicePing,
    Field(discriminator="type"),
]

VOICE_CLIENT_ADAPTER: TypeAdapter[VoiceClientMessage] = TypeAdapter(VoiceClientMessage)
