/** Helpers shared by the state, store, and component tests. Not imported by app code. */

import { FIXTURES, type FixtureName } from "@/contract/fixtures.generated";
import type { AgentEvent, EventOf, SessionSnapshot, Trace } from "@/contract/protocol";

import { createInitialState, reduce } from "./reducer";
import { EMPTY_SESSION_TOTALS } from "./turn";
import type { ConversationAction, ConversationState } from "./types";

/** Recursively freeze a value so any mutation by the code under test throws. */
export function deepFreeze<T>(value: T): T {
  if (typeof value === "object" && value !== null && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const item of Object.values(value)) {
      deepFreeze(item);
    }
  }
  return value;
}

export function fold(
  actions: readonly ConversationAction[],
  initial: ConversationState = createInitialState(),
): ConversationState {
  return actions.reduce((state, action) => reduce(deepFreeze(state), deepFreeze(action)), initial);
}

export function asActions(events: readonly AgentEvent[]): ConversationAction[] {
  return events.map((event) => ({ type: "event", event }));
}

/** Fold a whole fixture the way the store does: request, events, stream end. */
export function replayFixture(
  name: FixtureName,
  initial: ConversationState = createInitialState(),
): ConversationState {
  const events = FIXTURES[name];
  const started = events.find((event) => event.type === "turn.started");
  return fold(
    [
      {
        type: "request.started",
        localId: `local:${name}`,
        text: started?.type === "turn.started" ? started.user_message.text : "",
        channel: "chat",
        actionDecision: null,
        retryOf: null,
      },
      ...asActions(events),
      { type: "request.finished" },
    ],
    initial,
  );
}

export function eventOf<T extends AgentEvent["type"]>(name: FixtureName, type: T): EventOf<T> {
  const event = FIXTURES[name].find((item) => item.type === type);
  if (!event) {
    throw new Error(`fixture ${name} has no ${type} event`);
  }
  return event as EventOf<T>;
}

export function traceOf(name: FixtureName): Trace {
  return eventOf(name, "trace").trace;
}

/** The snapshot a server would return after the given fixtures ran as successive turns. */
export function snapshotOf(names: readonly FixtureName[]): SessionSnapshot {
  const snapshot: SessionSnapshot = {
    session_id: "sess_restored",
    created_at: "2026-01-15T17:00:00Z",
    updated_at: "2026-01-15T17:05:00Z",
    customer: null,
    transcript: [],
    pending_action: null,
    tickets: [],
    turn_count: names.length,
    chaos: {
      llm_timeout: false,
      llm_rate_limit: false,
      llm_server_error: false,
      llm_all_down: false,
      tool_failure: "off",
      tool_failure_target: null,
      tool_slow_ms: 0,
      retrieval_down: false,
      sticky: false,
    },
    totals: EMPTY_SESSION_TOTALS,
  };
  for (const name of names) {
    for (const event of FIXTURES[name]) {
      if (event.type === "turn.started") {
        snapshot.transcript.push(event.user_message);
      } else if (event.type === "message.completed") {
        snapshot.transcript.push(event.message);
      } else if (event.type === "customer.updated") {
        snapshot.customer = event.customer;
      } else if (event.type === "action.proposed") {
        snapshot.pending_action = event.action;
      } else if (event.type === "turn.completed") {
        snapshot.totals = {
          ...snapshot.totals,
          turns: snapshot.totals.turns + 1,
          cost_usd: snapshot.totals.cost_usd + event.totals.cost_usd,
          total_latency_ms: snapshot.totals.total_latency_ms + event.totals.latency_ms,
        };
      }
    }
  }
  return snapshot;
}
