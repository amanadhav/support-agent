/** Inline conversation notices derived from fallback and guardrail records. */

import type { FallbackRecord, GuardrailRecord } from "@/contract/protocol";

import type { Notice } from "./types";

const FALLBACK_TITLES: Record<FallbackRecord["reason"], string> = {
  timeout: "Model timed out",
  rate_limit: "Model rate limited",
  overloaded: "Model overloaded",
  server_error: "Model error",
  connection: "Connection problem",
  refusal: "Model declined",
  truncated: "Reply was cut short",
  circuit_open: "Provider paused",
  tool_failure: "Tool failed",
  retrieval_down: "Policy search unavailable",
};

const GUARDRAIL_TITLES: Record<GuardrailRecord["kind"], string> = {
  out_of_scope: "Outside support scope",
  low_confidence: "Low retrieval confidence",
  ungrounded: "Answer not grounded in sources",
  prompt_injection: "Suspicious instructions ignored",
  unsafe: "Unsafe request",
};

const GUARDRAIL_OUTCOMES: Record<GuardrailRecord["outcome"], string> = {
  declined: "declined",
  escalated: "escalated to a human",
  regenerated: "answer regenerated",
  flagged: "flagged",
};

function humanize(value: string): string {
  const spaced = value.replace(/[_.-]+/g, " ").trim();
  return spaced === "" ? "Notice" : spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/** Target reached when no model could answer: the turn ran in degraded mode. */
export const DEGRADED_TARGET = "degraded";

/**
 * A fallback hop is shown inline only when the server attached a customer-facing notice.
 * Silent hops still appear in the drawer.
 */
export function noticeFromFallback(record: FallbackRecord, index: number): Notice | null {
  if (!record.user_notice) {
    return null;
  }
  return {
    id: `fallback-${index}`,
    source: "fallback",
    tone: record.to_target === DEGRADED_TARGET ? "warning" : "info",
    title: FALLBACK_TITLES[record.reason] ?? humanize(record.reason),
    detail: record.user_notice,
  };
}

export function noticeFromGuardrail(record: GuardrailRecord, index: number): Notice {
  const title = GUARDRAIL_TITLES[record.kind] ?? humanize(record.kind);
  const outcome = GUARDRAIL_OUTCOMES[record.outcome] ?? humanize(record.outcome).toLowerCase();
  return {
    id: `guardrail-${index}`,
    source: "guardrail",
    tone: record.outcome === "declined" || record.outcome === "regenerated" ? "info" : "warning",
    title: `${title}: ${outcome}`,
    detail: record.detail,
  };
}

/** Notices for a turn rebuilt from its stored trace, in the order they were raised. */
export function noticesFromRecords(
  fallbacks: readonly FallbackRecord[],
  guardrails: readonly GuardrailRecord[],
): Notice[] {
  const notices: Notice[] = [];
  fallbacks.forEach((record, index) => {
    const notice = noticeFromFallback(record, index);
    if (notice) {
      notices.push(notice);
    }
  });
  guardrails.forEach((record, index) => {
    notices.push(noticeFromGuardrail(record, index));
  });
  return notices;
}
