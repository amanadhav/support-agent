/**
 * What the inspector shows for one turn. The trace is authoritative once the server sends
 * it. Until then the same panels are fed from what the live stream has produced so far.
 */

import type {
  FallbackRecord,
  GuardrailRecord,
  LLMCallRecord,
  PromptTrace,
  RetrievalResult,
  Span,
  ToolCallRecord,
  Trace,
  TurnTotals,
  VerificationRecord,
} from "@/contract/protocol";
import type { TurnView } from "@/state/types";

export interface Inspection {
  turnId: string;
  /** trace: the server's record of the finished turn. live: assembled from stream events. */
  source: "trace" | "live";
  trace: Trace | null;
  spans: Span[];
  llmCalls: LLMCallRecord[];
  toolCalls: ToolCallRecord[];
  retrieval: RetrievalResult | null;
  verification: VerificationRecord | null;
  guardrails: GuardrailRecord[];
  fallbacks: FallbackRecord[];
  prompt: PromptTrace | null;
  totals: TurnTotals | null;
}

export function inspect(turn: TurnView): Inspection {
  const { trace } = turn;
  if (trace) {
    return {
      turnId: turn.id,
      source: "trace",
      trace,
      spans: trace.spans,
      llmCalls: trace.llm_calls,
      toolCalls: trace.tool_calls,
      retrieval: trace.retrieval,
      verification: trace.verification,
      guardrails: trace.guardrails,
      fallbacks: trace.fallbacks,
      prompt: trace.prompt,
      totals: trace.totals,
    };
  }
  const toolCalls: ToolCallRecord[] = [];
  for (const tool of Object.values(turn.tools)) {
    if (tool.status === "running" || tool.status === "cancelled") {
      continue;
    }
    toolCalls.push({
      call_id: tool.callId,
      name: tool.name,
      input: tool.input,
      status: tool.status,
      output: tool.output,
      error: tool.error,
      attempts: tool.attempts,
      latency_ms: tool.latencyMs ?? 0,
      start_ms: tool.startMs ?? 0,
    });
  }
  return {
    turnId: turn.id,
    source: "live",
    trace: null,
    spans: turn.steps
      .filter((step) => step.status === "running" || step.status === "done" || step.status === "error" || step.status === "skipped")
      .map((step) => ({
        span_id: step.id,
        kind: step.kind as Span["kind"],
        label: step.label,
        status: step.status as Span["status"],
        start_ms: step.startMs ?? 0,
        latency_ms: step.latencyMs,
        detail: step.detail,
      })),
    llmCalls: turn.llmCalls,
    toolCalls,
    retrieval: turn.retrieval,
    verification: turn.verification,
    guardrails: turn.guardrails,
    fallbacks: turn.fallbacks,
    prompt: null,
    totals: turn.totals,
  };
}
