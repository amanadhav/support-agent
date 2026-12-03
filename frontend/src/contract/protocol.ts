/**
 * The event protocol as the app consumes it: the named unions and runtime guards on top of
 * the generated contract types. See docs/CONTRACT.md at the repository root.
 */

import type { AgentEvent } from "./generated";

export type * from "./generated";
export { CONTRACT_VERSION } from "./generated";

export type AgentEventType = AgentEvent["type"];

/** The event interface that carries a given `type` discriminator. */
export type EventOf<T extends AgentEventType> = Extract<AgentEvent, { type: T }>;

// The Python contract declares these as inline literals, so the schema has no named
// definition for them. They are derived from the events that carry them.
export type TurnStatus = EventOf<"turn.completed">["status"];
export type StepKind = EventOf<"step">["kind"];
export type StepStatus = EventOf<"step">["status"];

/**
 * Every event type in the contract. The mapped type makes the compiler reject this object
 * when the generated union gains or loses a member, so the list cannot drift.
 */
const EVENT_TYPE_TABLE: { readonly [T in AgentEventType]: true } = {
  session: true,
  "turn.started": true,
  step: true,
  retrieval: true,
  "tool.started": true,
  "tool.progress": true,
  "tool.finished": true,
  "customer.updated": true,
  "message.delta": true,
  "message.completed": true,
  "action.proposed": true,
  "action.result": true,
  escalation: true,
  guardrail: true,
  verification: true,
  "llm.call": true,
  fallback: true,
  trace: true,
  "turn.completed": true,
  error: true,
  heartbeat: true,
  "voice.ready": true,
  transcript: true,
  "voice.state": true,
  "tts.audio.start": true,
  "tts.audio.end": true,
};

export const EVENT_TYPES = Object.keys(EVENT_TYPE_TABLE) as AgentEventType[];

const VOICE_EVENT_TYPES = [
  "voice.ready",
  "transcript",
  "voice.state",
  "tts.audio.start",
  "tts.audio.end",
] as const satisfies readonly AgentEventType[];

export type VoiceEventType = (typeof VOICE_EVENT_TYPES)[number];

/** Events that only travel over the voice WebSocket. */
export type VoiceEvent = EventOf<VoiceEventType>;

/** Events shared by the chat stream and the voice socket: everything a turn can produce. */
export type ChatEvent = Exclude<AgentEvent, VoiceEvent>;

/** Events that end a stream's turn: nothing else for that turn follows them. */
export type TerminalEvent = EventOf<"turn.completed" | "error">;

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isKnownEventType(type: unknown): type is AgentEventType {
  return typeof type === "string" && Object.hasOwn(EVENT_TYPE_TABLE, type);
}

/**
 * Shallow structural guard: an object whose `type` is a known discriminator. Payload fields
 * are trusted to follow the contract, which the backend enforces with strict models.
 */
export function isAgentEvent(value: unknown): value is AgentEvent {
  return isRecord(value) && isKnownEventType(value.type);
}

export function isEventOfType<T extends AgentEventType>(
  event: AgentEvent,
  type: T,
): event is EventOf<T> {
  return event.type === type;
}

export function isVoiceEvent(event: AgentEvent): event is VoiceEvent {
  return (VOICE_EVENT_TYPES as readonly string[]).includes(event.type);
}

export function isTerminalEvent(event: AgentEvent): event is TerminalEvent {
  return event.type === "turn.completed" || event.type === "error";
}

export type ParsedEvent =
  | { kind: "event"; event: AgentEvent }
  /** Well-formed, but a type this client build does not know. Forward compatible: skip it. */
  | { kind: "unknown"; type: string }
  | { kind: "invalid"; reason: string };

/** Classify a decoded JSON payload from the stream without ever throwing. */
export function parseAgentEvent(payload: unknown): ParsedEvent {
  if (!isRecord(payload)) {
    return { kind: "invalid", reason: "payload is not an object" };
  }
  if (typeof payload.type !== "string" || payload.type === "") {
    return { kind: "invalid", reason: "payload has no type" };
  }
  if (!isKnownEventType(payload.type)) {
    return { kind: "unknown", type: payload.type };
  }
  return { kind: "event", event: payload as unknown as AgentEvent };
}
