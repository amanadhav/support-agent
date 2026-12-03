/** Small constructors and predicates shared by the reducer and the restore logic. */

import type { Channel, SessionTotals } from "@/contract/protocol";

import type { TurnRequest, TurnView } from "./types";

export const EMPTY_SESSION_TOTALS: SessionTotals = {
  turns: 0,
  llm_calls: 0,
  tool_calls: 0,
  input_tokens: 0,
  output_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  cost_usd: 0,
  total_latency_ms: 0,
};

export function createTurn(id: string, channel: Channel, request: TurnRequest): TurnView {
  return {
    id,
    channel,
    phase: "pending",
    acknowledged: false,
    request,
    user: { id: `${id}:user`, text: request.text, createdAt: null },
    assistant: null,
    steps: [],
    tools: {},
    retrieval: null,
    llmCalls: [],
    verification: null,
    guardrails: [],
    fallbacks: [],
    notices: [],
    proposals: [],
    actionResults: [],
    tickets: [],
    trace: null,
    totals: null,
    error: null,
    startedAt: null,
  };
}

/** A turn that has not reached a final status yet. */
export function isLive(turn: TurnView): boolean {
  return turn.phase === "pending" || turn.phase === "running";
}

/** `tool:<call_id>` in live step events, `span_tool:<call_id>` in trace spans. */
export function callIdFromStepId(stepId: string): string | null {
  const match = /(?:^|_)tool:(.+)$/.exec(stepId);
  return match?.[1] ?? null;
}
