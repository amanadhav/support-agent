/* eslint-disable */
// GENERATED FILE. Do not edit.
// Source: contracts/events.schema.json (copied to src/contract/events.schema.json).
// Regenerate with: npm run gen:contract

export type AgentEvent =
  | SessionEvent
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
  | TtsAudioEnd;
export type Channel = "chat" | "voice";
export type Tier = "free" | "pro" | "enterprise";
export type VerificationLevel = "none" | "email" | "pin";
export type ConfidenceBand = "high" | "medium" | "low";
export type VoiceClientMessage = VoiceHello | VoiceUserTranscript | VoiceInterrupt | VoicePing;

/**
 * Index of the root models of contract version 1.0.0.
 */
export interface ContractModels {
  AgentEvent: AgentEvent;
  VoiceClientMessage: VoiceClientMessage;
  ChatStreamRequest: ChatStreamRequest;
  SessionSnapshot: SessionSnapshot;
  InterruptRequest: InterruptRequest;
  InterruptResponse: InterruptResponse;
  HealthResponse: HealthResponse;
  ConfigResponse: ConfigResponse;
  Trace: Trace;
  ChaosFlags: ChaosFlags;
}
/**
 * First event of every stream.
 */
export interface SessionEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "session";
  session_id: string;
  channel: Channel;
  customer: CustomerContext | null;
  resumed: boolean;
}
/**
 * What the session knows about the verified customer. Built up by tool results.
 */
export interface CustomerContext {
  customer_id: string;
  name: string;
  email: string;
  company: string | null;
  tier: Tier;
  verification: VerificationLevel;
  subscription_status: string | null;
  contract_status: string | null;
}
export interface TurnStarted {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "turn.started";
  channel: Channel;
  user_message: DisplayMessage;
}
/**
 * User-facing transcript entry. Chat and voice turns share one transcript.
 */
export interface DisplayMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  channel: Channel;
  turn_id: string;
  created_at: string;
  interrupted: boolean;
  citations: Citation[];
}
export interface Citation {
  n: number;
  chunk_id: string;
  doc_id: string;
  title: string;
  section: string;
}
/**
 * Live status of one pipeline step. Re-emitted with the same step_id as it progresses.
 */
export interface StepEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "step";
  step_id: string;
  kind:
    | "intake"
    | "intent"
    | "retrieval"
    | "gate"
    | "reasoning"
    | "tool"
    | "verification"
    | "finalize"
    | "fallback";
  label: string;
  status: "running" | "done" | "error" | "skipped";
  detail: string | null;
  latency_ms: number | null;
}
export interface RetrievalEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "retrieval";
  result: RetrievalResult;
}
export interface RetrievalResult {
  query: string;
  tier_filter: string | null;
  strategy: string;
  hits: RetrievedChunk[];
  confidence: Confidence;
  latency_ms: number;
}
export interface RetrievedChunk {
  chunk_id: string;
  doc_id: string;
  title: string;
  section: string;
  tier: string;
  text: string;
  rank: number;
  score: number;
  dense_score: number | null;
  sparse_score: number | null;
}
export interface Confidence {
  band: ConfidenceBand;
  score: number;
  high_threshold: number;
  low_threshold: number;
  reason: string | null;
}
export interface ToolStarted {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "tool.started";
  call_id: string;
  name: string;
  input: {
    [k: string]: unknown;
  };
  attempt: number;
}
export interface ToolProgress {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "tool.progress";
  call_id: string;
  name: string;
  message: string;
  pct: number | null;
}
export interface ToolFinished {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "tool.finished";
  record: ToolCallRecord;
}
export interface ToolCallRecord {
  call_id: string;
  name: string;
  input: {
    [k: string]: unknown;
  };
  status: "ok" | "error" | "denied" | "needs_confirmation";
  output: {
    [k: string]: unknown;
  } | null;
  error: ToolError | null;
  attempts: number;
  latency_ms: number;
  start_ms: number;
}
export interface ToolError {
  code: string;
  message: string;
  retryable: boolean;
}
/**
 * Identity, tier, or contract knowledge changed. Drives the header badge.
 */
export interface CustomerUpdated {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "customer.updated";
  customer: CustomerContext | null;
}
export interface MessageDelta {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "message.delta";
  message_id: string;
  text: string;
  reset: boolean;
}
/**
 * Exactly one per turn. Carries the final text, even for canned or fallback replies.
 */
export interface MessageCompleted {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "message.completed";
  message: DisplayMessage;
}
export interface ActionProposed {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "action.proposed";
  action: PendingAction;
}
/**
 * A side-effectful action the agent proposed and the customer has not confirmed yet.
 */
export interface PendingAction {
  action_id: string;
  action: string;
  params: {
    [k: string]: unknown;
  };
  summary: string;
  proposed_turn: number;
  created_at: string;
  expires_at: string | null;
}
export interface ActionResult {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "action.result";
  action_id: string;
  action: string;
  status: "executed" | "cancelled" | "failed" | "expired";
  receipt: {
    [k: string]: unknown;
  } | null;
  message: string | null;
}
export interface EscalationEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "escalation";
  ticket: Ticket;
}
export interface Ticket {
  ticket_id: string;
  reason: string;
  summary: string;
  priority: "low" | "normal" | "high" | "urgent";
  queue: string;
  created_at: string;
}
export interface GuardrailEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "guardrail";
  record: GuardrailRecord;
}
export interface GuardrailRecord {
  kind: "out_of_scope" | "low_confidence" | "ungrounded" | "prompt_injection" | "unsafe";
  outcome: "declined" | "escalated" | "regenerated" | "flagged";
  detail: string;
}
export interface VerificationEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "verification";
  record: VerificationRecord;
}
export interface VerificationRecord {
  verdict: "grounded" | "ungrounded" | "skipped" | "error";
  unsupported_claims: string[];
  outcome: "none" | "regenerated" | "escalated";
  latency_ms: number | null;
}
export interface LLMCallEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "llm.call";
  record: LLMCallRecord;
}
export interface LLMCallRecord {
  call_id: string;
  purpose: string;
  provider: string;
  model: string;
  status: "ok" | "error";
  attempts: number;
  ttft_ms: number | null;
  latency_ms: number;
  usage: Usage;
  cost_usd: number;
  stop_reason: string | null;
  error_kind: string | null;
  fallback_from: string | null;
  start_ms: number;
}
export interface Usage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
}
export interface FallbackEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "fallback";
  record: FallbackRecord;
}
export interface FallbackRecord {
  reason:
    | "timeout"
    | "rate_limit"
    | "overloaded"
    | "server_error"
    | "connection"
    | "refusal"
    | "truncated"
    | "circuit_open"
    | "tool_failure"
    | "retrieval_down";
  from_target: string;
  to_target: string;
  user_notice: string | null;
}
export interface TraceEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "trace";
  trace: Trace;
}
/**
 * Everything the observability drawer shows for one turn.
 */
export interface Trace {
  turn_id: string;
  session_id: string;
  channel: Channel;
  status: "completed" | "interrupted" | "failed" | "escalated" | "declined";
  started_at: string;
  ended_at: string | null;
  user_text: string;
  assistant_text: string | null;
  intent: string | null;
  spans: Span[];
  llm_calls: LLMCallRecord[];
  tool_calls: ToolCallRecord[];
  retrieval: RetrievalResult | null;
  verification: VerificationRecord | null;
  guardrails: GuardrailRecord[];
  fallbacks: FallbackRecord[];
  prompt: PromptTrace | null;
  totals: TurnTotals;
}
export interface Span {
  span_id: string;
  kind:
    | "intake"
    | "intent"
    | "retrieval"
    | "gate"
    | "reasoning"
    | "tool"
    | "verification"
    | "finalize"
    | "fallback";
  label: string;
  status: "running" | "done" | "error" | "skipped";
  start_ms: number;
  latency_ms: number | null;
  detail: string | null;
}
/**
 * What the agent model saw on its final call of the turn. PII-redacted.
 */
export interface PromptTrace {
  system: string;
  context: string | null;
  messages: Message[];
  tools: string[];
}
/**
 * Model-facing conversation message. Provider adapters translate to and from this shape.
 */
export interface Message {
  role: "user" | "assistant";
  content: (TextBlock | ToolUseBlock | ToolResultBlock | OpaqueBlock)[];
}
export interface TextBlock {
  type: "text";
  text: string;
}
export interface ToolUseBlock {
  type: "tool_use";
  id: string;
  name: string;
  input: {
    [k: string]: unknown;
  };
}
export interface ToolResultBlock {
  type: "tool_result";
  tool_use_id: string;
  content: string;
  is_error: boolean;
}
/**
 * Provider-specific block (for example reasoning state).
 *
 * It must be replayed verbatim to the provider that produced it and dropped for any other.
 */
export interface OpaqueBlock {
  type: "opaque";
  provider: string;
  data: {
    [k: string]: unknown;
  };
}
export interface TurnTotals {
  latency_ms: number;
  ttft_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  llm_calls: number;
  tool_calls: number;
}
/**
 * Always the last event of a turn, emitted exactly once, also on failure or interruption.
 */
export interface TurnCompleted {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "turn.completed";
  status: "completed" | "interrupted" | "failed" | "escalated" | "declined";
  totals: TurnTotals;
}
/**
 * The request could not be processed at all (bad input, session busy, internal error).
 */
export interface ErrorEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "error";
  code: string;
  message: string;
  retryable: boolean;
}
export interface Heartbeat {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "heartbeat";
}
export interface VoiceReady {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "voice.ready";
  engine: "browser" | "server";
  stt: string | null;
  tts: string | null;
  input_sample_rate: number | null;
  output_sample_rate: number | null;
}
/**
 * Live speech to text result for the customer's speech (server engine only).
 */
export interface TranscriptEvent {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "transcript";
  utterance_id: string;
  text: string;
  final: boolean;
}
export interface VoiceState {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "voice.state";
  state: "idle" | "listening" | "thinking" | "speaking";
}
/**
 * Binary frames that follow, until tts.audio.end, are PCM16 audio for this utterance.
 */
export interface TtsAudioStart {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "tts.audio.start";
  utterance_id: string;
  text: string;
  sample_rate: number;
}
export interface TtsAudioEnd {
  seq: number;
  ts: number;
  turn_id: string | null;
  type: "tts.audio.end";
  utterance_id: string;
  cancelled: boolean;
}
/**
 * First client frame on the voice WebSocket.
 */
export interface VoiceHello {
  type?: "hello";
  session_id?: string | null;
  engine?: "browser" | "server";
  sample_rate?: number | null;
}
/**
 * Browser engine: speech recognised on the device. A final transcript starts a turn.
 */
export interface VoiceUserTranscript {
  type?: "user.transcript";
  text: string;
  final?: boolean;
}
/**
 * Barge-in or stop. heard_text is what was actually spoken before the customer cut in.
 */
export interface VoiceInterrupt {
  type?: "interrupt";
  reason?: "barge_in" | "user_stop";
  heard_text?: string | null;
}
export interface VoicePing {
  type?: "ping";
}
/**
 * Body of POST /api/chat/stream. The response is a text/event-stream of AgentEvent.
 */
export interface ChatStreamRequest {
  session_id?: string | null;
  message: string;
  channel?: Channel;
  client_message_id?: string | null;
  action_decision?: ActionDecision | null;
  chaos?: ChaosFlags | null;
}
/**
 * The customer pressed Confirm or Cancel on an action card.
 */
export interface ActionDecision {
  action_id: string;
  decision: "confirm" | "cancel";
}
/**
 * Failure injection switches used to demonstrate resilience. Demo and test only.
 */
export interface ChaosFlags {
  llm_timeout: boolean;
  llm_rate_limit: boolean;
  llm_server_error: boolean;
  llm_all_down: boolean;
  tool_failure: "off" | "once" | "always";
  tool_failure_target: string | null;
  tool_slow_ms: number;
  retrieval_down: boolean;
  sticky: boolean;
}
/**
 * GET /api/sessions/{id}. Enough to restore the UI after a reload.
 */
export interface SessionSnapshot {
  session_id: string;
  created_at: string;
  updated_at: string;
  customer: CustomerContext | null;
  transcript: DisplayMessage[];
  pending_action: PendingAction | null;
  tickets: Ticket[];
  turn_count: number;
  chaos: ChaosFlags;
  totals: SessionTotals;
}
export interface SessionTotals {
  turns: number;
  llm_calls: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  total_latency_ms: number;
}
/**
 * POST /api/sessions/{id}/interrupt.
 */
export interface InterruptRequest {
  turn_id?: string | null;
  heard_text?: string | null;
}
export interface InterruptResponse {
  interrupted: boolean;
}
export interface HealthResponse {
  status: "ok" | "degraded" | "down";
  version: string;
  checks: {
    [k: string]: HealthCheck;
  };
}
export interface HealthCheck {
  status: "ok" | "degraded" | "down";
  detail: string | null;
}
/**
 * GET /api/config. Capabilities the UI adapts to.
 */
export interface ConfigResponse {
  version: string;
  mock_llm: boolean;
  llm: {
    [k: string]: unknown;
  };
  rag: RagInfo | null;
  voice: VoiceCapabilities;
  chaos_enabled: boolean;
  demo_accounts: DemoAccount[];
}
export interface RagInfo {
  strategy: string;
  embedding_model: string;
  top_k: number;
  high_threshold: number;
  low_threshold: number;
  documents: number | null;
  chunks: number | null;
}
export interface VoiceCapabilities {
  browser: boolean;
  server: boolean;
  stt: string | null;
  tts: string | null;
  input_sample_rate: number | null;
  output_sample_rate: number | null;
}
export interface DemoAccount {
  email: string;
  name: string;
  tier: string;
  pin_hint: string;
  scenario: string;
}

export const CONTRACT_VERSION = "1.0.0";
