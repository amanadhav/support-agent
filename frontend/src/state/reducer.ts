/**
 * The pure reducer that folds protocol events and request lifecycle actions into view state.
 *
 * Rules it keeps:
 * - It never throws. Unknown event types and unexpected orderings leave the state usable.
 * - Untouched turns keep their object identity, so memoised turn components skip rendering.
 * - It never reads the clock or generates ids. Everything it needs arrives in the action.
 */

import type {
  AgentEvent,
  Channel,
  EventOf,
  SessionTotals,
  ToolCallRecord,
  Trace,
  TurnStatus,
  TurnTotals,
} from "@/contract/protocol";

import { noticeFromFallback, noticeFromGuardrail } from "./notices";
import { turnsFromSnapshot, viewsFromTrace } from "./restore";
import { callIdFromStepId, createTurn, EMPTY_SESSION_TOTALS, isLive } from "./turn";
import type {
  ActionResultView,
  ConversationAction,
  ConversationState,
  StepView,
  ToolView,
  TurnError,
  TurnView,
} from "./types";

/** Progress lines kept per tool call. Older ones are dropped so a chatty tool stays bounded. */
export const MAX_TOOL_PROGRESS = 50;

export const STREAM_ENDED_ERROR: TurnError = {
  code: "STREAM_ENDED",
  message: "The connection closed before the reply finished.",
  retryable: true,
};

export function createInitialState(): ConversationState {
  return {
    sessionId: null,
    customer: null,
    connection: "idle",
    turns: [],
    activeTurnId: null,
    pendingAction: null,
    resolvedActions: {},
    totals: EMPTY_SESSION_TOTALS,
    degraded: null,
    banner: null,
  };
}

// ----------------------------------------------------------------------------- helpers

function replaceTurn(
  state: ConversationState,
  turnId: string,
  update: (turn: TurnView) => TurnView,
): ConversationState {
  let changed = false;
  const turns = state.turns.map((turn) => {
    if (turn.id !== turnId) {
      return turn;
    }
    const next = update(turn);
    changed ||= next !== turn;
    return next;
  });
  return changed ? { ...state, turns } : state;
}

function findTurn(state: ConversationState, turnId: string | null): TurnView | undefined {
  return turnId === null ? undefined : state.turns.find((turn) => turn.id === turnId);
}

/**
 * Resolve the turn an event belongs to, creating it when needed:
 * a pending local turn is adopted by the first event that names a server turn id, and an
 * id that was never announced opens a bare turn so its events are not lost.
 */
function ensureTurn(
  state: ConversationState,
  turnId: string | null,
  channel: Channel = "chat",
): [ConversationState, string] | null {
  if (turnId === null) {
    return state.activeTurnId === null ? null : [state, state.activeTurnId];
  }
  if (findTurn(state, turnId)) {
    return [state, turnId];
  }
  const active = findTurn(state, state.activeTurnId);
  if (active && !active.acknowledged && isLive(active)) {
    const adopted = replaceTurn(state, active.id, (turn) => ({
      ...turn,
      id: turnId,
      phase: "running",
      acknowledged: true,
    }));
    return [{ ...adopted, activeTurnId: turnId }, turnId];
  }
  const shell: TurnView = {
    ...createTurn(turnId, channel, { text: "", actionDecision: null }),
    phase: "running",
    acknowledged: true,
  };
  return [{ ...state, turns: [...state.turns, shell], activeTurnId: turnId }, turnId];
}

/**
 * Apply a progress event to its turn. A turn that already reached a final status is
 * frozen: a straggler that arrives after the customer pressed stop must not restart a
 * spinner or append text to a reply that was cut off.
 */
function inTurn(
  state: ConversationState,
  event: AgentEvent,
  update: (turn: TurnView) => TurnView,
): ConversationState {
  const resolved = ensureTurn(state, event.turn_id);
  if (!resolved) {
    return state;
  }
  const [next, turnId] = resolved;
  return replaceTurn(next, turnId, (turn) => (isLive(turn) ? update(turn) : turn));
}

function upsertBy<T>(items: readonly T[], item: T, same: (existing: T) => boolean): T[] {
  const index = items.findIndex(same);
  if (index === -1) {
    return [...items, item];
  }
  const next = [...items];
  next[index] = item;
  return next;
}

function offsetFrom(turn: TurnView, ts: number, latencyMs: number | null): number | null {
  if (turn.startedAt === null || ts <= 0) {
    return null;
  }
  // A step first seen already finished started `latency` before its event was stamped.
  return Math.max(0, ts - turn.startedAt - (latencyMs ?? 0));
}

function settleStepStatus(status: TurnStatus | "failed"): string {
  if (status === "failed") {
    return "error";
  }
  return status === "interrupted" ? "skipped" : "done";
}

/** A turn ended: nothing in it may keep spinning. */
function settleTurn(turn: TurnView, status: TurnStatus): TurnView {
  const steps = turn.steps.some((step) => step.status === "running")
    ? turn.steps.map((step) =>
        step.status === "running" ? { ...step, status: settleStepStatus(status) } : step,
      )
    : turn.steps;
  const hasRunningTool = Object.values(turn.tools).some((tool) => tool.status === "running");
  const tools = hasRunningTool
    ? Object.fromEntries(
        Object.entries(turn.tools).map(([callId, tool]) => [
          callId,
          tool.status === "running" ? { ...tool, status: "cancelled" as const } : tool,
        ]),
      )
    : turn.tools;
  const assistant = turn.assistant?.streaming
    ? { ...turn.assistant, streaming: false }
    : turn.assistant;
  return { ...turn, steps, tools, assistant };
}

function failTurn(turn: TurnView, error: TurnError): TurnView {
  return { ...settleTurn(turn, "failed"), phase: "failed", error };
}

function addTotals(session: SessionTotals, turn: TurnTotals): SessionTotals {
  return {
    turns: session.turns + 1,
    llm_calls: session.llm_calls + turn.llm_calls,
    tool_calls: session.tool_calls + turn.tool_calls,
    input_tokens: session.input_tokens + turn.input_tokens,
    output_tokens: session.output_tokens + turn.output_tokens,
    cache_read_tokens: session.cache_read_tokens + turn.cache_read_tokens,
    cache_write_tokens: session.cache_write_tokens + turn.cache_write_tokens,
    cost_usd: session.cost_usd + turn.cost_usd,
    total_latency_ms: session.total_latency_ms + turn.latency_ms,
  };
}

function toolStepStatus(status: ToolCallRecord["status"]): string {
  return status === "ok" || status === "needs_confirmation" ? "done" : "error";
}

/** Make sure a tool call has a row in the timeline even if its step event never arrives. */
function withToolStep(turn: TurnView, callId: string, name: string, ts: number): StepView[] {
  if (turn.steps.some((step) => step.callId === callId)) {
    return turn.steps;
  }
  return [
    ...turn.steps,
    {
      id: `tool:${callId}`,
      kind: "tool",
      label: name,
      status: "running",
      detail: null,
      latencyMs: null,
      startMs: offsetFrom(turn, ts, null),
      callId,
      origin: "tool",
    },
  ];
}

function runningTool(callId: string, name: string): ToolView {
  return {
    callId,
    name,
    input: {},
    status: "running",
    attempts: 1,
    progress: [],
    pct: null,
    output: null,
    error: null,
    latencyMs: null,
    startMs: null,
  };
}

// ----------------------------------------------------------------------------- events

function onTurnStarted(state: ConversationState, event: EventOf<"turn.started">) {
  const message = event.user_message;
  const resolved = ensureTurn(state, event.turn_id ?? message.turn_id, event.channel);
  if (!resolved) {
    return state;
  }
  const [next, turnId] = resolved;
  const started = replaceTurn(next, turnId, (turn) => ({
    ...turn,
    channel: event.channel,
    phase: isLive(turn) ? "running" : turn.phase,
    acknowledged: true,
    request: { ...turn.request, text: turn.request.text || message.text },
    user: { id: message.id, text: message.text, createdAt: message.created_at },
    startedAt: event.ts > 0 ? event.ts : turn.startedAt,
  }));
  return { ...started, activeTurnId: turnId };
}

function onStep(turn: TurnView, event: EventOf<"step">): TurnView {
  const existing = turn.steps.find((step) => step.id === event.step_id);
  const callId = callIdFromStepId(event.step_id);
  // A synthesised tool row is replaced by the server's own step for the same call.
  const synthesised = existing
    ? undefined
    : turn.steps.find((step) => step.origin === "tool" && callId !== null && step.callId === callId);
  const previous = existing ?? synthesised;
  const step: StepView = {
    id: event.step_id,
    kind: event.kind,
    label: event.label,
    status: event.status,
    detail: event.detail ?? previous?.detail ?? null,
    latencyMs: event.latency_ms ?? previous?.latencyMs ?? null,
    startMs: previous?.startMs ?? offsetFrom(turn, event.ts, event.latency_ms),
    callId,
    origin: "server",
  };
  return { ...turn, steps: upsertBy(turn.steps, step, (item) => item === previous) };
}

function onToolStarted(turn: TurnView, event: EventOf<"tool.started">): TurnView {
  const existing = turn.tools[event.call_id];
  const tool: ToolView = {
    ...(existing ?? runningTool(event.call_id, event.name)),
    name: event.name,
    input: event.input,
    status: "running",
    attempts: Math.max(event.attempt, existing?.attempts ?? 1),
    startMs: existing?.startMs ?? offsetFrom(turn, event.ts, null),
  };
  return {
    ...turn,
    tools: { ...turn.tools, [event.call_id]: tool },
    steps: withToolStep(turn, event.call_id, event.name, event.ts),
  };
}

function onToolProgress(turn: TurnView, event: EventOf<"tool.progress">): TurnView {
  const existing = turn.tools[event.call_id] ?? runningTool(event.call_id, event.name);
  const progress = [...existing.progress, { message: event.message, pct: event.pct }];
  const tool: ToolView = {
    ...existing,
    progress: progress.slice(-MAX_TOOL_PROGRESS),
    pct: event.pct ?? existing.pct,
  };
  return {
    ...turn,
    tools: { ...turn.tools, [event.call_id]: tool },
    steps: withToolStep(turn, event.call_id, event.name, event.ts),
  };
}

function onToolFinished(turn: TurnView, event: EventOf<"tool.finished">): TurnView {
  const record = event.record;
  const existing = turn.tools[record.call_id] ?? runningTool(record.call_id, record.name);
  const tool: ToolView = {
    ...existing,
    name: record.name,
    input: record.input,
    status: record.status,
    attempts: record.attempts,
    pct: record.status === "ok" ? 1 : existing.pct,
    output: record.output,
    error: record.error,
    latencyMs: record.latency_ms,
    startMs: record.start_ms,
  };
  const steps = withToolStep(turn, record.call_id, record.name, event.ts).map((step) =>
    step.origin === "tool" && step.callId === record.call_id
      ? { ...step, status: toolStepStatus(record.status), latencyMs: record.latency_ms }
      : step,
  );
  return { ...turn, tools: { ...turn.tools, [record.call_id]: tool }, steps };
}

function onMessageDelta(turn: TurnView, event: EventOf<"message.delta">): TurnView {
  const current = turn.assistant;
  if (!current || current.id !== event.message_id) {
    return {
      ...turn,
      assistant: {
        id: event.message_id,
        text: event.text,
        streaming: true,
        interrupted: false,
        citations: [],
        createdAt: null,
      },
    };
  }
  if (!current.streaming) {
    return turn; // a late delta for a message that already completed
  }
  return {
    ...turn,
    assistant: { ...current, text: event.reset ? event.text : current.text + event.text },
  };
}

/**
 * The final text is authoritative, also for a turn the customer already stopped: the
 * server may have truncated the reply to what was actually seen.
 */
function onMessageCompleted(state: ConversationState, event: EventOf<"message.completed">) {
  const message = event.message;
  const resolved = ensureTurn(state, event.turn_id ?? message.turn_id);
  if (!resolved) {
    return state;
  }
  const [next, turnId] = resolved;
  return replaceTurn(next, turnId, (turn) => ({
    ...turn,
    assistant: {
      id: message.id,
      text: message.text,
      streaming: false,
      interrupted: message.interrupted || turn.phase === "interrupted",
      citations: message.citations,
      createdAt: message.created_at,
    },
  }));
}

function onActionProposed(state: ConversationState, event: EventOf<"action.proposed">) {
  const action = event.action;
  const next = inTurn(state, event, (turn) => ({
    ...turn,
    proposals: upsertBy(turn.proposals, action, (item) => item.action_id === action.action_id),
  }));
  return { ...next, pendingAction: action };
}

function onActionResult(state: ConversationState, event: EventOf<"action.result">) {
  const result: ActionResultView = {
    actionId: event.action_id,
    action: event.action,
    status: event.status,
    receipt: event.receipt,
    message: event.message,
  };
  const next = inTurn(state, event, (turn) => ({
    ...turn,
    actionResults: upsertBy(turn.actionResults, result, (item) => item.actionId === result.actionId),
  }));
  return {
    ...next,
    resolvedActions: { ...next.resolvedActions, [result.actionId]: result },
    pendingAction: next.pendingAction?.action_id === result.actionId ? null : next.pendingAction,
  };
}

function onFallback(state: ConversationState, event: EventOf<"fallback">) {
  const next = inTurn(state, event, (turn) => {
    const notice = noticeFromFallback(event.record, turn.fallbacks.length);
    return {
      ...turn,
      fallbacks: [...turn.fallbacks, event.record],
      notices: notice ? [...turn.notices, notice] : turn.notices,
    };
  });
  return { ...next, degraded: event.record };
}

/**
 * Attach a trace to its turn. A live turn gets its totals from turn.completed. A turn that
 * ended without one (stopped by the customer) takes them from the trace, counted once.
 */
function attachTrace(state: ConversationState, turnId: string, trace: Trace): ConversationState {
  const turn = findTurn(state, turnId);
  if (!turn) {
    return state;
  }
  const uncounted = !isLive(turn) && turn.totals === null;
  const next = replaceTurn(state, turnId, (current) => ({
    ...current,
    trace,
    totals: uncounted ? trace.totals : current.totals,
  }));
  return uncounted ? { ...next, totals: addTotals(next.totals, trace.totals) } : next;
}

function onTrace(state: ConversationState, event: EventOf<"trace">) {
  const resolved = ensureTurn(state, event.turn_id ?? event.trace.turn_id);
  if (!resolved) {
    return state;
  }
  const [next, turnId] = resolved;
  return attachTrace(next, turnId, event.trace);
}

function onTurnCompleted(state: ConversationState, event: EventOf<"turn.completed">) {
  const turn = findTurn(state, event.turn_id ?? state.activeTurnId);
  if (!turn || !isLive(turn)) {
    return state; // unknown turn, or a duplicate completion that must not be counted twice
  }
  const next = replaceTurn(state, turn.id, (current) => ({
    ...settleTurn(current, event.status),
    phase: event.status,
    totals: event.totals,
  }));
  return {
    ...next,
    activeTurnId: next.activeTurnId === turn.id ? null : next.activeTurnId,
    totals: addTotals(next.totals, event.totals),
    degraded: turn.fallbacks.length === 0 ? null : next.degraded,
  };
}

function onErrorEvent(state: ConversationState, event: EventOf<"error">) {
  const error: TurnError = {
    code: event.code,
    message: event.message,
    retryable: event.retryable,
  };
  const turn = findTurn(state, event.turn_id ?? state.activeTurnId);
  if (!turn || !isLive(turn)) {
    return { ...state, banner: error };
  }
  const next = replaceTurn(state, turn.id, (current) => failTurn(current, error));
  return { ...next, activeTurnId: next.activeTurnId === turn.id ? null : next.activeTurnId };
}

/** Fold one protocol event into the state. Unknown or irrelevant events change nothing. */
export function applyEvent(input: ConversationState, event: AgentEvent): ConversationState {
  const state: ConversationState =
    input.connection === "connecting" ? { ...input, connection: "streaming" } : input;

  switch (event.type) {
    case "session":
      return { ...state, sessionId: event.session_id, customer: event.customer };
    case "turn.started":
      return onTurnStarted(state, event);
    case "step":
      return inTurn(state, event, (turn) => onStep(turn, event));
    case "retrieval":
      return inTurn(state, event, (turn) => ({ ...turn, retrieval: event.result }));
    case "tool.started":
      return inTurn(state, event, (turn) => onToolStarted(turn, event));
    case "tool.progress":
      return inTurn(state, event, (turn) => onToolProgress(turn, event));
    case "tool.finished":
      return inTurn(state, event, (turn) => onToolFinished(turn, event));
    case "customer.updated":
      return { ...state, customer: event.customer };
    case "message.delta":
      return inTurn(state, event, (turn) => onMessageDelta(turn, event));
    case "message.completed":
      return onMessageCompleted(state, event);
    case "action.proposed":
      return onActionProposed(state, event);
    case "action.result":
      return onActionResult(state, event);
    case "escalation":
      return inTurn(state, event, (turn) => ({
        ...turn,
        tickets: upsertBy(
          turn.tickets,
          event.ticket,
          (item) => item.ticket_id === event.ticket.ticket_id,
        ),
      }));
    case "guardrail":
      return inTurn(state, event, (turn) => ({
        ...turn,
        guardrails: [...turn.guardrails, event.record],
        notices: [...turn.notices, noticeFromGuardrail(event.record, turn.guardrails.length)],
      }));
    case "verification":
      return inTurn(state, event, (turn) => ({ ...turn, verification: event.record }));
    case "llm.call":
      return inTurn(state, event, (turn) => ({
        ...turn,
        llmCalls: upsertBy(
          turn.llmCalls,
          event.record,
          (item) => item.call_id === event.record.call_id,
        ),
      }));
    case "fallback":
      return onFallback(state, event);
    case "trace":
      return onTrace(state, event);
    case "turn.completed":
      return onTurnCompleted(state, event);
    case "error":
      return onErrorEvent(state, event);
    case "heartbeat":
    // Voice events are handled by the voice layer, not by the conversation view.
    case "voice.ready":
    case "transcript":
    case "voice.state":
    case "tts.audio.start":
    case "tts.audio.end":
      return state;
    default:
      // A type this build does not know (a newer server). Forward compatible: ignore it.
      return state;
  }
}

// ----------------------------------------------------------------------------- lifecycle

function endActiveTurn(
  state: ConversationState,
  update: (turn: TurnView) => TurnView,
): ConversationState {
  const active = findTurn(state, state.activeTurnId);
  if (!active || !isLive(active)) {
    return { ...state, activeTurnId: null };
  }
  return { ...replaceTurn(state, active.id, update), activeTurnId: null };
}

/** Attach traces fetched after the fact to finished turns that do not have one yet. */
function mergeTraces(state: ConversationState, traces: readonly Trace[]): ConversationState {
  let next = state;
  for (const trace of traces) {
    const turn = findTurn(next, trace.turn_id);
    if (!turn || isLive(turn) || turn.trace) {
      continue;
    }
    // The stored trace is the complete record: rebuild the turn's details from it.
    next = replaceTurn(next, turn.id, (current) => ({ ...current, ...viewsFromTrace(trace) }));
    next = attachTrace(next, turn.id, trace);
  }
  return next;
}

export function reduce(state: ConversationState, action: ConversationAction): ConversationState {
  switch (action.type) {
    case "event":
      return applyEvent(state, action.event);

    case "request.started": {
      const kept = state.turns.filter(
        (turn) => !(turn.id === action.retryOf && !turn.acknowledged && !isLive(turn)),
      );
      const turn = createTurn(action.localId, action.channel, {
        text: action.text,
        actionDecision: action.actionDecision,
      });
      return {
        ...state,
        turns: [...kept, turn],
        activeTurnId: turn.id,
        connection: "connecting",
        banner: null,
      };
    }

    case "request.finished":
      // Without turn.completed the stream was cut short, whatever the HTTP layer says.
      return {
        ...endActiveTurn(state, (turn) => failTurn(turn, STREAM_ENDED_ERROR)),
        connection: "idle",
      };

    case "request.failed": {
      const active = findTurn(state, state.activeTurnId);
      const hadLiveTurn = active !== undefined && isLive(active);
      const next = endActiveTurn(state, (turn) => failTurn(turn, action.error));
      return {
        ...next,
        connection: "error",
        banner: hadLiveTurn ? next.banner : action.error,
      };
    }

    case "request.aborted":
      return {
        ...endActiveTurn(state, (turn) => {
          const settled = settleTurn(turn, "interrupted");
          return {
            ...settled,
            phase: "interrupted",
            assistant: settled.assistant ? { ...settled.assistant, interrupted: true } : null,
          };
        }),
        connection: "idle",
      };

    case "assistant.interrupted": {
      const { message } = action;
      return replaceTurn(state, action.turnId, (turn) =>
        turn.assistant
          ? {
              ...turn,
              assistant: {
                ...turn.assistant,
                text: message ? message.text : turn.assistant.text,
                citations: message ? message.citations : turn.assistant.citations,
                interrupted: true,
              },
            }
          : turn,
      );
    }

    case "session.restored": {
      const turns = turnsFromSnapshot(action.snapshot, action.traces);
      const last = turns.at(-1);
      return {
        sessionId: action.snapshot.session_id,
        customer: action.snapshot.customer,
        connection: "idle",
        turns,
        activeTurnId: null,
        pendingAction: action.snapshot.pending_action,
        resolvedActions: {},
        totals: action.snapshot.totals,
        degraded: last?.fallbacks.at(-1) ?? null,
        banner: null,
      };
    }

    case "traces.merged":
      return mergeTraces(state, action.traces);

    case "banner.dismissed":
      return state.banner ? { ...state, banner: null } : state;

    case "session.reset":
      return createInitialState();

    default:
      return state;
  }
}
