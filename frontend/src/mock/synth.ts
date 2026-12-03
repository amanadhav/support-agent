/**
 * Scripted turns for flows the canonical fixtures do not cover: resolving a proposed
 * action, handing off to a human, and a tool that keeps failing. They are built with the
 * same event types and ordering rules as the fixtures (docs/CONTRACT.md).
 */

import type { CustomerContext, PendingAction, Ticket } from "@/contract/protocol";

import { ScriptBuilder, type TimedEvent, type TurnContext } from "./script";

const AGENT_MODEL = "claude-sonnet-5-5";
const FAST_MODEL = "claude-haiku-5-5";

function formatUsd(value: unknown): string {
  return typeof value === "number" ? `$${value.toFixed(2)}` : "the amount";
}

function intent(script: ScriptBuilder, detail: string): ScriptBuilder {
  script.step("intent", "intent", "Understanding the request", "running");
  script.llm({
    callId: "call_intent",
    purpose: "intent",
    model: FAST_MODEL,
    latencyMs: 280,
    inputTokens: 405,
    outputTokens: 30,
    costUsd: 0.0004,
  });
  return script.step("intent", "intent", "Understanding the request", "done", {
    detail,
    afterMs: 260,
  });
}

function agentCall(script: ScriptBuilder, outputTokens: number): ScriptBuilder {
  return script.llm({
    callId: "call_agent",
    purpose: "agent",
    model: AGENT_MODEL,
    latencyMs: 1100,
    ttftMs: 380,
    inputTokens: 3200,
    outputTokens,
    costUsd: 0.0068,
  });
}

/** The customer confirmed a pending action: it runs and a receipt comes back. */
export function confirmActionScript(context: TurnContext, action: PendingAction): TimedEvent[] {
  const script = new ScriptBuilder(context).begin();
  intent(script, "action_confirmation");
  script.step("reason", "reasoning", "Carrying out the action", "running");
  const receipt = {
    reference: `rcpt_${context.turnId}`,
    ...action.params,
    processed_at: script.now(600),
    settles_in_days: 5,
  };
  script.tool({
    callId: "call_exec",
    name: "execute_action",
    input: { action: action.action, action_id: action.action_id, confirmed: true },
    progress: ["Confirmation received", "Submitting to billing"],
    status: "ok",
    output: { status: "executed", reference: receipt.reference },
    workMs: 540,
  });
  script.add({
    type: "action.result",
    action_id: action.action_id,
    action: action.action,
    status: "executed",
    receipt,
    message: "Completed",
  });
  const outcome =
    action.action === "issue_refund"
      ? `I have refunded ${formatUsd(action.params.amount_usd)} to the card on file. ` +
        `Your reference is ${receipt.reference} and the money should arrive within 5 business days.`
      : `That is complete. Your reference is ${receipt.reference}.`;
  const text = `Done. ${outcome} Is there anything else I can help with?`;
  script.say(text);
  agentCall(script, 58);
  script.step("reason", "reasoning", "Carrying out the action", "done");
  return script.finish("completed", text, { intent: "account_action" });
}

/** The customer declined a pending action: nothing changes. */
export function cancelActionScript(context: TurnContext, action: PendingAction): TimedEvent[] {
  const script = new ScriptBuilder(context).begin();
  intent(script, "action_cancellation");
  script.step("reason", "reasoning", "Cancelling the request", "running");
  script.add({
    type: "action.result",
    action_id: action.action_id,
    action: action.action,
    status: "cancelled",
    receipt: null,
    message: "Cancelled by the customer. Nothing was changed.",
  });
  const text =
    "No problem, I have cancelled that request and nothing was changed on your account. " +
    "Let me know if you would like to do something else.";
  script.say(text);
  agentCall(script, 34);
  script.step("reason", "reasoning", "Cancelling the request", "done");
  return script.finish("completed", text, { intent: "account_action" });
}

/** A decision arrived for an action the session no longer holds. */
export function expiredActionScript(context: TurnContext, actionId: string): TimedEvent[] {
  const script = new ScriptBuilder(context).begin();
  intent(script, "action_confirmation");
  script.step("gate", "gate", "Checking the pending action", "error", {
    detail: "no pending action with this id",
  });
  script.add({
    type: "action.result",
    action_id: actionId,
    action: "unknown",
    status: "expired",
    receipt: null,
    message: "This request is no longer pending.",
  });
  const text =
    "That request is no longer waiting for confirmation, so I have not changed anything. " +
    "Tell me what you would like to do and I will set it up again.";
  script.say(text);
  return script.finish("completed", text, { intent: "account_action" });
}

/** The customer asked for a person: a ticket is opened and the turn ends escalated. */
export function handoffScript(context: TurnContext, customer: CustomerContext | null): TimedEvent[] {
  const script = new ScriptBuilder(context).begin();
  intent(script, "handoff_request");
  script.step("reason", "reasoning", "Arranging a handoff", "running");
  const ticket: Ticket = {
    ticket_id: `NIM-${48200 + context.turnIndex}`,
    reason: "customer_requested_human",
    summary: customer
      ? `${customer.name} (${customer.tier}) asked to speak with a person.`
      : "An unverified customer asked to speak with a person.",
    priority: customer?.tier === "enterprise" ? "high" : "normal",
    queue: "tier2",
    created_at: script.now(420),
  };
  script.tool({
    callId: "call_ticket",
    name: "create_ticket",
    input: { reason: ticket.reason, priority: ticket.priority },
    progress: ["Summarising the conversation", "Routing to the tier 2 queue"],
    status: "ok",
    output: { ticket_id: ticket.ticket_id, queue: ticket.queue },
    workMs: 420,
  });
  script.add({ type: "escalation", ticket });
  const text =
    `I have opened ticket ${ticket.ticket_id} with our tier 2 team and included a summary of ` +
    "this conversation, so you will not need to repeat yourself. A specialist will reply by " +
    "email, usually within one business day.";
  script.say(text);
  agentCall(script, 52);
  script.step("reason", "reasoning", "Arranging a handoff", "done");
  return script.finish("escalated", text, { intent: "handoff_request" });
}

/** Chaos `tool_failure: always`: the account lookup exhausts its retries. */
export function toolFailureScript(context: TurnContext, toolName: string | null): TimedEvent[] {
  const name = toolName ?? "verify_identity";
  const script = new ScriptBuilder(context).begin();
  intent(script, "account_action");
  script.step("reason", "reasoning", "Planning next steps", "running");
  script.tool({
    callId: "call_f1",
    name,
    input: { email: "b***@startup.example" },
    progress: ["Looking up the account"],
    status: "error",
    error: {
      code: "UPSTREAM_TIMEOUT",
      message: "The account service did not answer in time.",
      retryable: true,
    },
    attempts: 3,
    workMs: 300,
  });
  script.add({
    type: "fallback",
    record: {
      reason: "tool_failure",
      from_target: name,
      to_target: "degraded",
      user_notice: "An account system is not responding. I can open a ticket instead.",
    },
  });
  const text =
    "I could not reach our account system just now, so I cannot look up your billing details. " +
    "I can open a ticket so a specialist follows up, or you can try again in a few minutes.";
  script.say(text);
  agentCall(script, 44);
  script.step("reason", "reasoning", "Planning next steps", "done");
  return script.finish("completed", text, { intent: "account_action" });
}
