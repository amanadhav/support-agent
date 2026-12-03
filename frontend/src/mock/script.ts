/**
 * A script is the list of events one mock turn emits, each with the pause that precedes it.
 * Scripts come from two places: a canonical contract fixture adapted to the live mock
 * session (`scriptFromFixture`), or the builder below for flows the fixtures do not cover.
 * Either way the backend stamps `seq` and `ts` when it emits, like the real transport.
 */

import type {
  AgentEvent,
  Channel,
  Citation,
  LLMCallRecord,
  Span,
  ToolCallRecord,
  Trace,
  TurnStatus,
  TurnTotals,
} from "@/contract/protocol";

export interface TimedEvent {
  /** Milliseconds to wait after the previous event before emitting this one. */
  delayMs: number;
  event: AgentEvent;
}

export interface TurnContext {
  sessionId: string;
  turnId: string;
  /** Session turn index of this turn, starting at 1. */
  turnIndex: number;
  userText: string;
  channel: Channel;
  /** Wall clock time the turn starts, epoch milliseconds. */
  startedAt: number;
}

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;

/** An event before the transport stamps it. */
export type EventDraft = DistributiveOmit<AgentEvent, "seq" | "ts" | "turn_id">;

const ISO_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/;

function mapStrings(value: unknown, map: (text: string) => string): unknown {
  if (typeof value === "string") {
    return map(value);
  }
  if (Array.isArray(value)) {
    return value.map((item) => mapStrings(item, map));
  }
  if (typeof value === "object" && value !== null) {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [key, mapStrings(item, map)]),
    );
  }
  return value;
}

/**
 * Adapt a recorded fixture to the current mock session: ids become the session's own, the
 * recorded customer wording is replaced by what was actually typed, timestamps move to now,
 * and the original gaps between events are kept as the pacing.
 */
export function scriptFromFixture(fixture: readonly AgentEvent[], context: TurnContext): TimedEvent[] {
  const recorded = {
    sessionId: "",
    turnId: "",
    startedAt: fixture[0]?.ts ?? 0,
  };
  const renames = new Map<string, string>();
  for (const event of fixture) {
    if (event.type === "session") {
      recorded.sessionId = event.session_id;
    } else if (event.type === "turn.started" && event.turn_id) {
      recorded.turnId = event.turn_id;
    } else if (event.type === "message.completed") {
      renames.set(event.message.id, `msg_${context.turnId}`);
    } else if (event.type === "action.proposed") {
      renames.set(event.action.action_id, `act_${context.turnId}`);
    }
  }
  // Longest ids first, so an id that contains another one is replaced as a whole.
  renames.set(recorded.sessionId, context.sessionId);
  renames.set(recorded.turnId, context.turnId);
  const ordered = [...renames.entries()]
    .filter(([from]) => from !== "")
    .sort(([a], [b]) => b.length - a.length);
  const shiftMs = context.startedAt - recorded.startedAt;

  const adapt = (text: string): string => {
    if (ISO_DATETIME.test(text)) {
      return new Date(Date.parse(text) + shiftMs).toISOString();
    }
    let out = text;
    for (const [from, to] of ordered) {
      out = out.split(from).join(to);
    }
    return out;
  };

  const script: TimedEvent[] = [];
  let previousTs = recorded.startedAt;
  for (const source of fixture) {
    const delayMs = Math.max(0, source.ts - previousTs);
    previousTs = source.ts;
    if (source.type === "session") {
      continue; // the backend emits its own session event for the live session
    }
    const event = mapStrings(source, adapt) as AgentEvent;
    if (event.type === "turn.started") {
      event.user_message.text = context.userText;
      event.channel = context.channel;
      event.user_message.channel = context.channel;
    } else if (event.type === "trace") {
      event.trace.user_text = context.userText;
      event.trace.channel = context.channel;
    } else if (event.type === "action.proposed") {
      event.action.proposed_turn = context.turnIndex;
    }
    script.push({ delayMs, event });
  }
  return script;
}

const DELTA_CHARS = 18;
const DELTA_GAP_MS = 35;

/** Builds a script event by event and assembles the matching trace as it goes. */
export class ScriptBuilder {
  readonly events: TimedEvent[] = [];
  private clockMs = 0;
  private firstTextMs: number | null = null;
  private readonly stepStarts = new Map<string, number>();
  private readonly spans: Span[] = [];
  private readonly llmCalls: LLMCallRecord[] = [];
  private readonly toolCalls: ToolCallRecord[] = [];
  private readonly extras: Pick<Trace, "guardrails" | "fallbacks"> = {
    guardrails: [],
    fallbacks: [],
  };

  constructor(private readonly context: TurnContext) {}

  get messageId(): string {
    return `msg_${this.context.turnId}`;
  }

  /** ISO timestamp at the current point of the script. */
  now(offsetMs = 0): string {
    return new Date(this.context.startedAt + this.clockMs + offsetMs).toISOString();
  }

  add(event: EventDraft, afterMs = 20): this {
    this.clockMs += afterMs;
    const stamped = { ...event, seq: 0, ts: 0, turn_id: this.context.turnId } as AgentEvent;
    if (stamped.type === "guardrail") {
      this.extras.guardrails.push(stamped.record);
    } else if (stamped.type === "fallback") {
      this.extras.fallbacks.push(stamped.record);
    }
    this.events.push({ delayMs: afterMs, event: stamped });
    return this;
  }

  begin(): this {
    return this.add({
      type: "turn.started",
      channel: this.context.channel,
      user_message: {
        id: `msg_user_${this.context.turnId}`,
        role: "user",
        text: this.context.userText,
        channel: this.context.channel,
        turn_id: this.context.turnId,
        created_at: this.now(),
        interrupted: false,
        citations: [],
      },
    });
  }

  step(
    stepId: string,
    kind: Span["kind"],
    label: string,
    status: Span["status"],
    options: { detail?: string; afterMs?: number } = {},
  ): this {
    const afterMs = options.afterMs ?? 20;
    const startedAt = this.stepStarts.get(stepId) ?? this.clockMs + afterMs;
    this.stepStarts.set(stepId, startedAt);
    const finished = status !== "running";
    const latencyMs = finished ? Math.max(1, this.clockMs + afterMs - startedAt) : null;
    if (finished) {
      this.spans.push({
        span_id: `span_${stepId}`,
        kind,
        label,
        status,
        start_ms: startedAt,
        latency_ms: latencyMs,
        detail: options.detail ?? null,
      });
    }
    return this.add(
      {
        type: "step",
        step_id: stepId,
        kind,
        label,
        status,
        detail: options.detail ?? null,
        latency_ms: latencyMs,
      },
      afterMs,
    );
  }

  /** One complete tool call: its timeline step, start, progress lines, and result. */
  tool(call: {
    callId: string;
    name: string;
    input: Record<string, unknown>;
    progress: string[];
    status: ToolCallRecord["status"];
    output?: Record<string, unknown>;
    error?: ToolCallRecord["error"];
    attempts?: number;
    workMs?: number;
  }): this {
    const stepId = `tool:${call.callId}`;
    const attempts = call.attempts ?? 1;
    const beatMs = Math.round((call.workMs ?? 360) / (call.progress.length + 1));
    this.step(stepId, "tool", call.name, "running");
    const startMs = this.clockMs;
    for (let attempt = 1; attempt <= attempts; attempt += 1) {
      this.add({
        type: "tool.started",
        call_id: call.callId,
        name: call.name,
        input: call.input,
        attempt,
      });
      call.progress.forEach((message, index) => {
        this.add(
          {
            type: "tool.progress",
            call_id: call.callId,
            name: call.name,
            message,
            pct: (index + 1) / (call.progress.length + 1),
          },
          beatMs,
        );
      });
      if (attempt < attempts) {
        this.add(
          {
            type: "tool.progress",
            call_id: call.callId,
            name: call.name,
            message: `Attempt ${attempt} failed, retrying`,
            pct: null,
          },
          beatMs,
        );
      }
    }
    const record: ToolCallRecord = {
      call_id: call.callId,
      name: call.name,
      input: call.input,
      status: call.status,
      output: call.output ?? null,
      error: call.error ?? null,
      attempts,
      latency_ms: this.clockMs + beatMs - startMs,
      start_ms: startMs,
    };
    this.toolCalls.push(record);
    this.add({ type: "tool.finished", record }, beatMs);
    const failed = call.status === "error" || call.status === "denied";
    return this.step(stepId, "tool", call.name, failed ? "error" : "done", {
      detail: call.error?.code,
    });
  }

  llm(call: {
    callId: string;
    purpose: string;
    model: string;
    latencyMs: number;
    inputTokens: number;
    outputTokens: number;
    costUsd: number;
    ttftMs?: number;
  }): this {
    const record: LLMCallRecord = {
      call_id: call.callId,
      purpose: call.purpose,
      provider: "anthropic",
      model: call.model,
      status: "ok",
      attempts: 1,
      ttft_ms: call.ttftMs ?? null,
      latency_ms: call.latencyMs,
      usage: {
        input_tokens: call.inputTokens,
        output_tokens: call.outputTokens,
        cache_read_tokens: 1800,
        cache_write_tokens: 0,
      },
      cost_usd: call.costUsd,
      stop_reason: "end_turn",
      error_kind: null,
      fallback_from: null,
      start_ms: Math.max(0, this.clockMs - call.latencyMs),
    };
    this.llmCalls.push(record);
    return this.add({ type: "llm.call", record });
  }

  /** Stream the reply in small deltas, paced like a real model. */
  say(text: string): this {
    for (let index = 0; index < text.length; index += DELTA_CHARS) {
      this.add(
        {
          type: "message.delta",
          message_id: this.messageId,
          text: text.slice(index, index + DELTA_CHARS),
          reset: false,
        },
        DELTA_GAP_MS,
      );
      this.firstTextMs ??= this.clockMs;
    }
    return this;
  }

  /** Close the turn: message.completed, trace, turn.completed. */
  finish(status: TurnStatus, text: string, options: { intent?: string; citations?: Citation[] } = {}): TimedEvent[] {
    this.add({
      type: "message.completed",
      message: {
        id: this.messageId,
        role: "assistant",
        text,
        channel: this.context.channel,
        turn_id: this.context.turnId,
        created_at: this.now(),
        interrupted: false,
        citations: options.citations ?? [],
      },
    });
    const totals: TurnTotals = {
      latency_ms: this.clockMs,
      ttft_ms: this.firstTextMs,
      input_tokens: this.llmCalls.reduce((sum, call) => sum + call.usage.input_tokens, 0),
      output_tokens: this.llmCalls.reduce((sum, call) => sum + call.usage.output_tokens, 0),
      cache_read_tokens: this.llmCalls.reduce((sum, call) => sum + call.usage.cache_read_tokens, 0),
      cache_write_tokens: 0,
      cost_usd: Number(this.llmCalls.reduce((sum, call) => sum + call.cost_usd, 0).toFixed(6)),
      llm_calls: this.llmCalls.length,
      tool_calls: this.toolCalls.length,
    };
    const trace: Trace = {
      turn_id: this.context.turnId,
      session_id: this.context.sessionId,
      channel: this.context.channel,
      status,
      started_at: new Date(this.context.startedAt).toISOString(),
      ended_at: this.now(),
      user_text: this.context.userText,
      assistant_text: text,
      intent: options.intent ?? null,
      spans: this.spans,
      llm_calls: this.llmCalls,
      tool_calls: this.toolCalls,
      retrieval: null,
      verification: null,
      guardrails: this.extras.guardrails,
      fallbacks: this.extras.fallbacks,
      prompt: null,
      totals,
    };
    this.add({ type: "trace", trace });
    this.add({ type: "turn.completed", status, totals });
    return this.events;
  }
}
