/**
 * View state: what the interface renders. It is derived from the event stream by the
 * reducer in ./reducer.ts and never mutated anywhere else.
 */

import type {
  ActionDecision,
  AgentEvent,
  Channel,
  Citation,
  CustomerContext,
  DisplayMessage,
  FallbackRecord,
  GuardrailRecord,
  LLMCallRecord,
  PendingAction,
  RetrievalResult,
  SessionSnapshot,
  SessionTotals,
  Ticket,
  ToolCallRecord,
  ToolError,
  Trace,
  TurnStatus,
  TurnTotals,
  VerificationRecord,
} from "@/contract/protocol";

/**
 * idle: no request in flight. connecting: request sent, nothing received yet.
 * streaming: events are arriving. error: the last request failed at the transport level.
 */
export type ConnectionStatus = "idle" | "connecting" | "streaming" | "error";

/** pending: sent but not acknowledged by turn.started. running: acknowledged and live. */
export type TurnPhase = "pending" | "running" | TurnStatus;

export interface StepView {
  id: string;
  /** A StepKind from the contract, or any string a newer server may send. */
  kind: string;
  label: string;
  /** A StepStatus from the contract, or any string a newer server may send. */
  status: string;
  detail: string | null;
  latencyMs: number | null;
  /** Offset from the start of the turn, when known. */
  startMs: number | null;
  /** Set for tool steps: the call whose card is rendered inside this step. */
  callId: string | null;
  /**
   * server: reported by a step event. tool: synthesised from a tool event that arrived
   * without its step, so the call still shows up in the timeline.
   */
  origin: "server" | "tool";
}

export interface ToolProgressEntry {
  message: string;
  pct: number | null;
}

/** cancelled is local only: the turn ended while the tool was still running. */
export type ToolStatus = "running" | "cancelled" | ToolCallRecord["status"];

export interface ToolView {
  callId: string;
  name: string;
  input: Record<string, unknown>;
  status: ToolStatus;
  attempts: number;
  progress: ToolProgressEntry[];
  /** Latest progress estimate between 0 and 1, when the tool reports one. */
  pct: number | null;
  output: Record<string, unknown> | null;
  error: ToolError | null;
  latencyMs: number | null;
  startMs: number | null;
}

export interface UserView {
  id: string;
  text: string;
  createdAt: string | null;
}

export interface AssistantView {
  id: string;
  text: string;
  streaming: boolean;
  interrupted: boolean;
  citations: Citation[];
  createdAt: string | null;
}

export type NoticeTone = "info" | "warning" | "danger";

export interface Notice {
  id: string;
  source: "fallback" | "guardrail";
  tone: NoticeTone;
  title: string;
  detail: string;
}

export interface ActionResultView {
  actionId: string;
  action: string;
  status: "executed" | "cancelled" | "failed" | "expired";
  receipt: Record<string, unknown> | null;
  message: string | null;
}

export interface TurnError {
  code: string;
  message: string;
  retryable: boolean;
}

/** What to send again when the customer retries a failed turn. */
export interface TurnRequest {
  text: string;
  actionDecision: ActionDecision | null;
}

export interface TurnView {
  /** The server turn id, or a local id while the turn is pending. */
  id: string;
  channel: Channel;
  phase: TurnPhase;
  /** False until the server acknowledged the turn with turn.started. */
  acknowledged: boolean;
  request: TurnRequest;
  user: UserView;
  assistant: AssistantView | null;
  steps: StepView[];
  tools: Record<string, ToolView>;
  retrieval: RetrievalResult | null;
  llmCalls: LLMCallRecord[];
  verification: VerificationRecord | null;
  guardrails: GuardrailRecord[];
  fallbacks: FallbackRecord[];
  notices: Notice[];
  proposals: PendingAction[];
  actionResults: ActionResultView[];
  tickets: Ticket[];
  trace: Trace | null;
  totals: TurnTotals | null;
  error: TurnError | null;
  /** Transport timestamp (epoch milliseconds) of turn.started, the origin for live offsets. */
  startedAt: number | null;
}

export interface ConversationState {
  sessionId: string | null;
  customer: CustomerContext | null;
  connection: ConnectionStatus;
  turns: TurnView[];
  /** The turn the current request is producing, if any. */
  activeTurnId: string | null;
  /** The proposal waiting for Confirm or Cancel. The session holds at most one. */
  pendingAction: PendingAction | null;
  /** Outcomes by action id, so a proposal card can show how it was resolved. */
  resolvedActions: Record<string, ActionResultView>;
  totals: SessionTotals;
  /** The latest fallback hop while the service is degraded, cleared by a clean turn. */
  degraded: FallbackRecord | null;
  /** A request-level error that could not be attached to a turn. */
  banner: TurnError | null;
}

export type ConversationAction =
  | { type: "event"; event: AgentEvent }
  | {
      type: "request.started";
      localId: string;
      text: string;
      channel: Channel;
      actionDecision: ActionDecision | null;
      /** A failed turn this request retries. It is dropped if the server never saw it. */
      retryOf: string | null;
    }
  /** The stream closed normally. */
  | { type: "request.finished" }
  /** The request failed at the transport level: network, HTTP status, stalled stream. */
  | { type: "request.failed"; error: TurnError }
  /** The customer pressed stop. */
  | { type: "request.aborted" }
  /**
   * A spoken reply that had already finished was cut short by the customer. `message` is
   * the stored (truncated) reply when the server returned it, otherwise only the flag is set.
   */
  | { type: "assistant.interrupted"; turnId: string; message: DisplayMessage | null }
  | { type: "session.restored"; snapshot: SessionSnapshot; traces: Trace[] }
  | { type: "traces.merged"; traces: Trace[] }
  | { type: "banner.dismissed" }
  | { type: "session.reset" };
