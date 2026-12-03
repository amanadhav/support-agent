/**
 * Rebuilds conversation turns from what the server stores: the session snapshot (transcript,
 * pending action, tickets) and the per-turn traces. Used after a page reload.
 */

import type {
  DisplayMessage,
  PendingAction,
  SessionSnapshot,
  Ticket,
  Trace,
} from "@/contract/protocol";

import { noticesFromRecords } from "./notices";
import { callIdFromStepId, createTurn } from "./turn";
import type { StepView, ToolView, TurnView } from "./types";

type TraceViews = Pick<
  TurnView,
  | "steps"
  | "tools"
  | "retrieval"
  | "llmCalls"
  | "verification"
  | "guardrails"
  | "fallbacks"
  | "notices"
>;

/** The parts of a turn view that a stored trace can reproduce. */
export function viewsFromTrace(trace: Trace): TraceViews {
  const tools: Record<string, ToolView> = {};
  for (const record of trace.tool_calls) {
    tools[record.call_id] = {
      callId: record.call_id,
      name: record.name,
      input: record.input,
      status: record.status,
      attempts: record.attempts,
      progress: [],
      pct: null,
      output: record.output,
      error: record.error,
      latencyMs: record.latency_ms,
      startMs: record.start_ms,
    };
  }

  // Tool spans normally carry the call id. When one does not, pair it with the next
  // unclaimed call of the same name so the card still lands on the right row.
  const claimed = new Set<string>();
  const steps: StepView[] = trace.spans.map((span) => {
    let callId = callIdFromStepId(span.span_id);
    if (callId !== null && !(callId in tools)) {
      callId = null;
    }
    if (callId === null && span.kind === "tool") {
      const match = trace.tool_calls.find(
        (record) => record.name === span.label && !claimed.has(record.call_id),
      );
      callId = match?.call_id ?? null;
    }
    if (callId !== null) {
      claimed.add(callId);
    }
    return {
      id: span.span_id,
      kind: span.kind,
      label: span.label,
      status: span.status,
      detail: span.detail,
      latencyMs: span.latency_ms,
      startMs: span.start_ms,
      callId,
      origin: "server",
    };
  });

  return {
    steps,
    tools,
    retrieval: trace.retrieval,
    llmCalls: trace.llm_calls,
    verification: trace.verification,
    guardrails: trace.guardrails,
    fallbacks: trace.fallbacks,
    notices: noticesFromRecords(trace.fallbacks, trace.guardrails),
  };
}

interface TurnMessages {
  user?: DisplayMessage;
  assistant?: DisplayMessage;
}

function parseTime(value: string | null | undefined): number | null {
  if (!value) {
    return null;
  }
  const time = Date.parse(value);
  return Number.isNaN(time) ? null : time;
}

function buildTurn(turnId: string, messages: TurnMessages, trace: Trace | undefined): TurnView {
  const { user, assistant } = messages;
  const text = user?.text ?? trace?.user_text ?? "";
  const channel = user?.channel ?? assistant?.channel ?? trace?.channel ?? "chat";
  const base = createTurn(turnId, channel, { text, actionDecision: null });

  let assistantView: TurnView["assistant"] = null;
  if (assistant) {
    assistantView = {
      id: assistant.id,
      text: assistant.text,
      streaming: false,
      interrupted: assistant.interrupted,
      citations: assistant.citations,
      createdAt: assistant.created_at,
    };
  } else if (trace?.assistant_text) {
    assistantView = {
      id: `${turnId}:assistant`,
      text: trace.assistant_text,
      streaming: false,
      interrupted: trace.status === "interrupted",
      citations: [],
      createdAt: trace.ended_at,
    };
  }

  return {
    ...base,
    ...(trace ? viewsFromTrace(trace) : {}),
    phase: trace?.status ?? (assistant?.interrupted ? "interrupted" : "completed"),
    acknowledged: true,
    user: {
      id: user?.id ?? base.user.id,
      text,
      createdAt: user?.created_at ?? trace?.started_at ?? null,
    },
    assistant: assistantView,
    trace: trace ?? null,
    totals: trace?.totals ?? null,
    startedAt: parseTime(trace?.started_at),
  };
}

function turnTime(turn: TurnView): number | null {
  return turn.startedAt ?? parseTime(turn.user.createdAt) ?? parseTime(turn.assistant?.createdAt);
}

/** The turn that proposed an action: the one whose tool output names it, else by index. */
function proposingTurnIndex(turns: readonly TurnView[], action: PendingAction): number {
  const byOutput = turns.findIndex((turn) =>
    Object.values(turn.tools).some((tool) => tool.output?.action_id === action.action_id),
  );
  if (byOutput !== -1) {
    return byOutput;
  }
  const byIndex = action.proposed_turn - 1;
  return byIndex >= 0 && byIndex < turns.length ? byIndex : turns.length - 1;
}

/** Tickets carry no turn id, so each goes to the last turn that started before it. */
function ticketTurnIndex(turns: readonly TurnView[], ticket: Ticket): number {
  const created = parseTime(ticket.created_at);
  let index = turns.length - 1;
  if (created === null) {
    return index;
  }
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const turn = turns[i];
    const time = turn ? turnTime(turn) : null;
    if (time !== null && time <= created) {
      index = i;
      break;
    }
  }
  return index;
}

export function turnsFromSnapshot(snapshot: SessionSnapshot, traces: readonly Trace[]): TurnView[] {
  const traceById = new Map(traces.map((trace) => [trace.turn_id, trace]));
  const messagesById = new Map<string, TurnMessages>();
  for (const message of snapshot.transcript) {
    const entry = messagesById.get(message.turn_id) ?? {};
    if (message.role === "user") {
      entry.user ??= message;
    } else {
      entry.assistant = message;
    }
    messagesById.set(message.turn_id, entry);
  }
  // A trace without transcript entries still becomes a turn, so nothing recorded is hidden.
  for (const trace of traces) {
    if (!messagesById.has(trace.turn_id)) {
      messagesById.set(trace.turn_id, {});
    }
  }

  let turns = [...messagesById.entries()].map(([turnId, messages]) =>
    buildTurn(turnId, messages, traceById.get(turnId)),
  );
  if (turns.every((turn) => turnTime(turn) !== null)) {
    turns = turns
      .map((turn, index) => ({ turn, index, time: turnTime(turn) ?? 0 }))
      .sort((a, b) => a.time - b.time || a.index - b.index)
      .map((entry) => entry.turn);
  }
  if (turns.length === 0) {
    return turns;
  }

  const attach = (index: number, update: (turn: TurnView) => TurnView) => {
    const turn = turns[index];
    if (turn) {
      turns[index] = update(turn);
    }
  };
  const action = snapshot.pending_action;
  if (action) {
    attach(proposingTurnIndex(turns, action), (turn) => ({ ...turn, proposals: [action] }));
  }
  for (const ticket of snapshot.tickets) {
    attach(ticketTurnIndex(turns, ticket), (turn) => ({
      ...turn,
      tickets: [...turn.tickets, ticket],
    }));
  }
  return turns;
}
