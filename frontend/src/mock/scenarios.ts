/** Chooses which scripted scenario answers a chat request in mock mode. */

import type { FixtureName } from "@/contract/fixtures.generated";
import type { ChaosFlags, ChatStreamRequest, PendingAction } from "@/contract/protocol";

export type ScenarioName =
  | FixtureName
  | "handoff"
  | "action_confirm"
  | "action_cancel"
  | "action_expired"
  | "tool_failure";

const AFFIRMATIVE = /^\s*(yes|yep|yeah|sure|ok(ay)?|confirm(ed)?|go ahead|do it|please do)\b/i;
const NEGATIVE = /^\s*(no|nope|cancel|stop|never ?mind|do not|don't)\b/i;

const HANDOFF =
  /\b(human|real person|someone|agent|representative|supervisor|manager|escalat\w*|hand ?off|speak (to|with)|talk (to|with))\b/i;
const ACCOUNT =
  /@|\b(charged twice|double charge|duplicate|refund (my|me|the)|my (account|subscription|invoice|charge|plan|billing)|cancel my|upgrade my)\b/i;
const RESILIENCE = /\b(api keys?|rotate|outage|degraded|fallback)\b/i;
const OUT_OF_SCOPE =
  /\b(weather|joke|poem|recipe|stock price|sports?|score|movie|capital of|translate|horoscope)\b/i;

/** True when any flag would take the language models or retrieval away. */
export function breaksAnswering(chaos: ChaosFlags): boolean {
  return (
    chaos.llm_all_down ||
    chaos.llm_timeout ||
    chaos.llm_rate_limit ||
    chaos.llm_server_error ||
    chaos.retrieval_down
  );
}

export interface ScenarioContext {
  pendingAction: PendingAction | null;
  chaos: ChaosFlags;
}

/**
 * Decision order mirrors the real agent: an explicit card decision first, then a spoken
 * confirmation of a pending action, then injected failures, then the wording of the message.
 */
export function pickScenario(
  request: Pick<ChatStreamRequest, "message" | "action_decision">,
  context: ScenarioContext,
): ScenarioName {
  const { pendingAction, chaos } = context;
  const decision = request.action_decision;
  if (decision) {
    if (!pendingAction || pendingAction.action_id !== decision.action_id) {
      return "action_expired";
    }
    return decision.decision === "confirm" ? "action_confirm" : "action_cancel";
  }
  const text = request.message;
  if (pendingAction && AFFIRMATIVE.test(text)) {
    return "action_confirm";
  }
  if (pendingAction && NEGATIVE.test(text)) {
    return "action_cancel";
  }
  if (breaksAnswering(chaos)) {
    return "fallback_degraded";
  }
  if (HANDOFF.test(text)) {
    return "handoff";
  }
  if (ACCOUNT.test(text)) {
    return chaos.tool_failure === "always" ? "tool_failure" : "tool_chain";
  }
  if (RESILIENCE.test(text)) {
    return "fallback_degraded";
  }
  if (OUT_OF_SCOPE.test(text)) {
    return "out_of_scope";
  }
  return "policy_answer";
}
