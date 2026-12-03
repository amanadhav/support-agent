import { describe, expect, it } from "vitest";

import { FIXTURE_NAMES, FIXTURES, type FixtureName } from "@/contract/fixtures.generated";
import type { AgentEvent, EventOf } from "@/contract/protocol";

import {
  applyEvent,
  createInitialState,
  MAX_TOOL_PROGRESS,
  reduce,
  STREAM_ENDED_ERROR,
} from "./reducer";
import { asActions, deepFreeze, eventOf, fold, replayFixture, snapshotOf, traceOf } from "./testing";
import { isLive } from "./turn";
import type { ConversationAction, ConversationState, TurnView } from "./types";

const BASE = { seq: 0, ts: 0, turn_id: "t1" } as const;

function started(text = "hello", turnId = "t1"): EventOf<"turn.started"> {
  return {
    seq: 0,
    ts: 1000,
    turn_id: turnId,
    type: "turn.started",
    channel: "chat",
    user_message: {
      id: `msg_user_${turnId}`,
      role: "user",
      text,
      channel: "chat",
      turn_id: turnId,
      created_at: "2026-01-15T17:00:00Z",
      interrupted: false,
      citations: [],
    },
  };
}

function request(localId = "local-1", text = "hello", retryOf: string | null = null): ConversationAction {
  return {
    type: "request.started",
    localId,
    text,
    channel: "chat",
    actionDecision: null,
    retryOf,
  };
}

function delta(text: string, reset = false, messageId = "m1"): EventOf<"message.delta"> {
  return { ...BASE, type: "message.delta", message_id: messageId, text, reset };
}

function step(stepId: string, status: string, extra: Partial<EventOf<"step">> = {}): AgentEvent {
  return {
    ...BASE,
    type: "step",
    step_id: stepId,
    kind: "reasoning",
    label: stepId,
    status: status as EventOf<"step">["status"],
    detail: null,
    latency_ms: null,
    ...extra,
  };
}

const TOTALS = {
  latency_ms: 1000,
  ttft_ms: 200,
  input_tokens: 100,
  output_tokens: 20,
  cache_read_tokens: 50,
  cache_write_tokens: 5,
  cost_usd: 0.01,
  llm_calls: 2,
  tool_calls: 1,
};

function completed(status: EventOf<"turn.completed">["status"] = "completed"): AgentEvent {
  return { ...BASE, type: "turn.completed", status, totals: TOTALS };
}

function onlyTurn(state: ConversationState): TurnView {
  expect(state.turns).toHaveLength(1);
  return state.turns[0] as TurnView;
}

function live(...events: AgentEvent[]): ConversationState {
  return fold([request(), { type: "event", event: started() }, ...asActions(events)]);
}

describe("replaying the canonical fixtures", () => {
  it("policy_answer: a grounded answer with citations", () => {
    const state = replayFixture("policy_answer");
    const turn = onlyTurn(state);
    const final = eventOf("policy_answer", "message.completed").message;

    expect(state.sessionId).toBe("sess_demo_policy");
    expect(state.connection).toBe("idle");
    expect(state.activeTurnId).toBeNull();
    expect(state.customer).toBeNull();
    expect(state.degraded).toBeNull();
    expect(state.banner).toBeNull();

    expect(turn.id).toBe("turn_policy_1");
    expect(turn.phase).toBe("completed");
    expect(turn.acknowledged).toBe(true);
    expect(turn.user.text).toBe("Can I get a refund three weeks after being charged?");
    expect(turn.assistant).toEqual({
      id: final.id,
      text: final.text,
      streaming: false,
      interrupted: false,
      citations: final.citations,
      createdAt: final.created_at,
    });
    expect(turn.assistant?.citations.map((citation) => citation.n)).toEqual([1, 2]);

    expect(turn.steps.map((item) => [item.id, item.status])).toEqual([
      ["intent", "done"],
      ["retrieve", "done"],
      ["gate", "done"],
      ["reason", "done"],
      ["verify", "done"],
    ]);
    expect(turn.steps.every((item) => item.latencyMs !== null && item.startMs !== null)).toBe(true);
    expect(turn.steps.find((item) => item.id === "intent")?.detail).toBe("policy_question");

    expect(turn.retrieval?.confidence.band).toBe("high");
    expect(turn.retrieval?.hits).toHaveLength(2);
    expect(turn.llmCalls.map((call) => call.purpose)).toEqual(["intent", "agent", "verify"]);
    expect(turn.verification?.verdict).toBe("grounded");
    expect(turn.notices).toEqual([]);
    expect(turn.trace).toEqual(traceOf("policy_answer"));
    expect(turn.totals).toEqual(eventOf("policy_answer", "turn.completed").totals);
    expect(turn.error).toBeNull();

    expect(state.totals).toMatchObject({
      turns: 1,
      llm_calls: 3,
      tool_calls: 0,
      input_tokens: 4042,
      output_tokens: 153,
      cache_read_tokens: 5400,
      total_latency_ms: 2260,
    });
    expect(state.totals.cost_usd).toBeCloseTo(0.0071);
  });

  it("tool_chain: identity, five tool calls, and a pending action", () => {
    const state = replayFixture("tool_chain");
    const turn = onlyTurn(state);

    expect(state.customer).toMatchObject({
      name: "Bob Tran",
      tier: "pro",
      verification: "email",
      subscription_status: "active",
      contract_status: "active",
    });

    const tools = Object.values(turn.tools);
    expect(tools.map((tool) => [tool.name, tool.status])).toEqual([
      ["verify_identity", "ok"],
      ["get_subscription", "ok"],
      ["get_contract_status", "ok"],
      ["search_tier_docs", "ok"],
      ["execute_action", "needs_confirmation"],
    ]);
    expect(turn.tools.call_t1).toMatchObject({
      input: { email: "b***@startup.example" },
      output: { verified: true, customer_id: "cus_bob", name: "Bob Tran", level: "email" },
      attempts: 1,
      latencyMs: 420,
      pct: 1,
    });
    expect(turn.tools.call_t1?.progress.map((entry) => entry.message)).toEqual([
      "Looking up the account",
      "Matching the email on file",
    ]);

    // Every tool call is anchored to exactly one timeline step.
    const toolSteps = turn.steps.filter((item) => item.kind === "tool");
    expect(toolSteps.map((item) => item.callId)).toEqual(Object.keys(turn.tools));
    expect(toolSteps.every((item) => item.status === "done" && item.origin === "server")).toBe(true);

    const proposed = eventOf("tool_chain", "action.proposed").action;
    expect(turn.proposals).toEqual([proposed]);
    expect(state.pendingAction).toEqual(proposed);
    expect(state.resolvedActions).toEqual({});
    expect(turn.assistant?.text).toContain("Shall I refund $588.00");
    expect(state.totals).toMatchObject({ turns: 1, llm_calls: 4, tool_calls: 5 });
  });

  it("fallback_degraded: notices for each hop and a degraded service", () => {
    const state = replayFixture("fallback_degraded");
    const turn = onlyTurn(state);

    expect(turn.phase).toBe("completed");
    expect(turn.fallbacks.map((record) => record.to_target)).toEqual([
      "anthropic/claude-haiku-5-5",
      "degraded",
    ]);
    expect(turn.notices).toEqual([
      {
        id: "fallback-0",
        source: "fallback",
        tone: "info",
        title: "Model timed out",
        detail: "The assistant is slow to respond. Trying a backup model.",
      },
      {
        id: "fallback-1",
        source: "fallback",
        tone: "warning",
        title: "Model rate limited",
        detail: "Our AI service is busy. Showing the closest policy passage instead.",
      },
    ]);
    expect(turn.steps.map((item) => [item.id, item.status])).toEqual([
      ["reason", "error"],
      ["fallback", "done"],
    ]);
    expect(state.degraded).toEqual(turn.fallbacks[1]);
    expect(turn.assistant?.text).toContain("API keys can be rotated");
  });

  it("out_of_scope: a declined turn with a guardrail notice", () => {
    const state = replayFixture("out_of_scope");
    const turn = onlyTurn(state);

    expect(turn.phase).toBe("declined");
    expect(turn.guardrails).toHaveLength(1);
    expect(turn.notices).toEqual([
      {
        id: "guardrail-0",
        source: "guardrail",
        tone: "info",
        title: "Outside support scope: declined",
        detail: "Weather is not a Nimbus Cloud support topic",
      },
    ]);
    expect(turn.retrieval).toBeNull();
    expect(state.degraded).toBeNull();
  });

  it("a clean turn after a degraded one clears the degraded state", () => {
    const degraded = replayFixture("fallback_degraded");
    expect(degraded.degraded).not.toBeNull();
    const recovered = replayFixture("policy_answer", degraded);
    expect(recovered.turns).toHaveLength(2);
    expect(recovered.degraded).toBeNull();
    expect(recovered.totals.turns).toBe(2);
    expect(recovered.totals.total_latency_ms).toBe(10600 + 2260);
  });
});

describe.each(FIXTURE_NAMES)("invariants at every step of %s", (name: FixtureName) => {
  const events = FIXTURES[name];

  it("holds after each event", () => {
    let state = reduce(createInitialState(), {
      type: "request.started",
      localId: "local",
      text: "typed text",
      channel: "chat",
      actionDecision: null,
      retryOf: null,
    });
    let streamed = "";
    let completedSeen = false;

    for (const event of events) {
      const before = state;
      state = applyEvent(deepFreeze(before), deepFreeze(event));

      // One request, one turn: the pending local turn is adopted, never duplicated.
      expect(state.turns).toHaveLength(1);
      const turn = state.turns[0] as TurnView;
      expect(state.connection).toBe("streaming");

      const liveTurns = state.turns.filter(isLive);
      if (event.type === "turn.completed") {
        completedSeen = true;
      }
      expect(liveTurns).toHaveLength(completedSeen ? 0 : 1);
      expect(state.activeTurnId).toBe(completedSeen ? null : turn.id);

      if (event.type === "message.delta") {
        streamed = event.reset ? event.text : streamed + event.text;
        expect(turn.assistant?.text).toBe(streamed);
        expect(turn.assistant?.streaming).toBe(true);
      }
      if (event.type === "message.completed") {
        // The contract: the final text equals the concatenated deltas.
        expect(event.message.text).toBe(streamed);
        expect(turn.assistant?.streaming).toBe(false);
      }

      const stepIds = turn.steps.map((item) => item.id);
      expect(new Set(stepIds).size).toBe(stepIds.length);
      for (const item of turn.steps) {
        if (item.callId !== null && item.status !== "running") {
          expect(turn.tools[item.callId]?.status ?? "pending").not.toBe("running");
        }
      }
      if (completedSeen) {
        expect(turn.steps.some((item) => item.status === "running")).toBe(false);
        expect(Object.values(turn.tools).some((tool) => tool.status === "running")).toBe(false);
      }
    }
  });

  it("is deterministic", () => {
    expect(replayFixture(name)).toEqual(replayFixture(name));
  });
});

describe("message streaming", () => {
  it("appends deltas and discards earlier text on reset", () => {
    const state = live(delta("Hel"), delta("lo"), delta("Retry: ", true), delta("done"));
    expect(onlyTurn(state).assistant).toMatchObject({ text: "Retry: done", streaming: true });
  });

  it("starts over when a delta names a different message", () => {
    const state = live(delta("first"), delta("second", false, "m2"));
    expect(onlyTurn(state).assistant).toMatchObject({ id: "m2", text: "second" });
  });

  it("ignores a delta that arrives after the message completed", () => {
    const message = { ...started().user_message, id: "m1", role: "assistant" as const, text: "final" };
    const state = live(delta("fin"), { ...BASE, type: "message.completed", message }, delta("al!"));
    expect(onlyTurn(state).assistant).toMatchObject({ text: "final", streaming: false });
  });
});

describe("steps and tools", () => {
  it("updates a step in place and keeps earlier detail when a later event has none", () => {
    const state = live(
      step("intent", "running", { detail: "classifying" }),
      step("reason", "running"),
      step("intent", "done", { latency_ms: 120 }),
    );
    expect(onlyTurn(state).steps).toMatchObject([
      { id: "intent", status: "done", detail: "classifying", latencyMs: 120 },
      { id: "reason", status: "running" },
    ]);
  });

  it("keeps unknown step kinds and statuses instead of rejecting them", () => {
    const state = live(step("x", "paused", { kind: "summarise" as EventOf<"step">["kind"] }));
    expect(onlyTurn(state).steps[0]).toMatchObject({ kind: "summarise", status: "paused" });
  });

  it("computes a step offset from the transport timestamps", () => {
    const state = live(
      step("a", "running", { ts: 1250 }),
      step("b", "done", { ts: 1900, latency_ms: 300 }),
    );
    expect(onlyTurn(state).steps.map((item) => item.startMs)).toEqual([250, 600]);
  });

  it("gives a tool call a timeline row when its step event never arrives", () => {
    const record = {
      call_id: "c1",
      name: "lookup",
      input: { id: 1 },
      status: "error" as const,
      output: null,
      error: { code: "UPSTREAM_TIMEOUT", message: "timed out", retryable: true },
      attempts: 3,
      latency_ms: 900,
      start_ms: 10,
    };
    const running = live({ ...BASE, type: "tool.progress", call_id: "c1", name: "lookup", message: "working", pct: 0.5 });
    expect(onlyTurn(running).steps).toMatchObject([
      { id: "tool:c1", kind: "tool", status: "running", callId: "c1", origin: "tool" },
    ]);
    expect(onlyTurn(running).tools.c1).toMatchObject({ status: "running", pct: 0.5 });

    const finished = applyEvent(running, { ...BASE, type: "tool.finished", record });
    expect(onlyTurn(finished).steps).toMatchObject([{ status: "error", latencyMs: 900 }]);
    expect(onlyTurn(finished).tools.c1).toMatchObject({
      status: "error",
      attempts: 3,
      error: record.error,
      pct: 0.5,
    });
  });

  it("replaces a synthesised tool row with the server step for the same call", () => {
    const state = live(
      { ...BASE, type: "tool.started", call_id: "c1", name: "lookup", input: {}, attempt: 1 },
      step("tool:c1", "done", { kind: "tool", label: "lookup", latency_ms: 50 }),
    );
    expect(onlyTurn(state).steps).toHaveLength(1);
    expect(onlyTurn(state).steps[0]).toMatchObject({
      id: "tool:c1",
      status: "done",
      origin: "server",
      callId: "c1",
    });
  });

  it("tracks retries: a second attempt keeps the progress log and raises the count", () => {
    const state = live(
      { ...BASE, type: "tool.started", call_id: "c1", name: "lookup", input: { a: 1 }, attempt: 1 },
      { ...BASE, type: "tool.progress", call_id: "c1", name: "lookup", message: "try 1", pct: null },
      { ...BASE, type: "tool.started", call_id: "c1", name: "lookup", input: { a: 1 }, attempt: 2 },
    );
    expect(onlyTurn(state).tools.c1).toMatchObject({ attempts: 2, status: "running" });
    expect(onlyTurn(state).tools.c1?.progress).toEqual([{ message: "try 1", pct: null }]);
    expect(onlyTurn(state).steps).toHaveLength(1);
  });

  it("bounds the progress log of a chatty tool", () => {
    const events: AgentEvent[] = Array.from({ length: MAX_TOOL_PROGRESS + 25 }, (_, index) => ({
      ...BASE,
      type: "tool.progress",
      call_id: "c1",
      name: "lookup",
      message: `line ${index}`,
      pct: null,
    }));
    const progress = onlyTurn(live(...events)).tools.c1?.progress ?? [];
    expect(progress).toHaveLength(MAX_TOOL_PROGRESS);
    expect(progress.at(-1)?.message).toBe(`line ${MAX_TOOL_PROGRESS + 24}`);
  });

  it("stops every spinner when the turn completes", () => {
    const state = live(
      step("reason", "running"),
      { ...BASE, type: "tool.started", call_id: "c1", name: "lookup", input: {}, attempt: 1 },
      completed("failed"),
    );
    const turn = onlyTurn(state);
    expect(turn.steps.map((item) => item.status)).toEqual(["error", "error"]);
    expect(turn.tools.c1?.status).toBe("cancelled");
  });
});

describe("actions, tickets, and customer", () => {
  const action = eventOf("tool_chain", "action.proposed").action;

  it("clears the pending action when its result arrives and remembers the outcome", () => {
    const state = live(
      { ...BASE, type: "action.proposed", action },
      {
        ...BASE,
        type: "action.result",
        action_id: action.action_id,
        action: action.action,
        status: "executed",
        receipt: { reference: "r1" },
        message: "Completed",
      },
    );
    expect(state.pendingAction).toBeNull();
    expect(state.resolvedActions[action.action_id]).toEqual({
      actionId: action.action_id,
      action: "issue_refund",
      status: "executed",
      receipt: { reference: "r1" },
      message: "Completed",
    });
    expect(onlyTurn(state).actionResults).toHaveLength(1);
  });

  it("keeps the pending action when a result is for a different action", () => {
    const state = live(
      { ...BASE, type: "action.proposed", action },
      {
        ...BASE,
        type: "action.result",
        action_id: "act_other",
        action: "x",
        status: "expired",
        receipt: null,
        message: null,
      },
    );
    expect(state.pendingAction).toEqual(action);
  });

  it("does not duplicate a proposal or a ticket that is announced twice", () => {
    const ticket = {
      ticket_id: "NIM-1",
      reason: "low_confidence",
      summary: "Needs a human",
      priority: "normal" as const,
      queue: "tier2",
      created_at: "2026-01-15T17:00:05Z",
    };
    const state = live(
      { ...BASE, type: "action.proposed", action },
      { ...BASE, type: "action.proposed", action },
      { ...BASE, type: "escalation", ticket },
      { ...BASE, type: "escalation", ticket: { ...ticket, summary: "Updated" } },
    );
    expect(onlyTurn(state).proposals).toHaveLength(1);
    expect(onlyTurn(state).tickets).toEqual([{ ...ticket, summary: "Updated" }]);
  });

  it("follows customer.updated, including a reset to unknown", () => {
    const customer = eventOf("tool_chain", "customer.updated").customer;
    const known = live({ ...BASE, type: "customer.updated", customer });
    expect(known.customer).toEqual(customer);
    expect(applyEvent(known, { ...BASE, type: "customer.updated", customer: null }).customer).toBeNull();
  });
});

describe("robustness", () => {
  it("ignores unknown event types and returns the same state object", () => {
    const state = live(delta("hi"));
    const unknown = { ...BASE, type: "tool.exploded", payload: 1 } as unknown as AgentEvent;
    expect(applyEvent(state, unknown)).toBe(state);
  });

  it("ignores heartbeats and voice events", () => {
    const state = live();
    expect(applyEvent(state, { ...BASE, type: "heartbeat" })).toBe(state);
    expect(applyEvent(state, { ...BASE, type: "voice.state", state: "speaking" })).toBe(state);
  });

  it("opens a bare turn for events of a turn that was never announced", () => {
    const state = fold(asActions([{ ...BASE, turn_id: "ghost", type: "message.delta", message_id: "m", text: "hi", reset: false }]));
    expect(onlyTurn(state)).toMatchObject({ id: "ghost", phase: "running", acknowledged: true });
    expect(onlyTurn(state).assistant?.text).toBe("hi");
  });

  it("adopts the pending turn when the first turn event is not turn.started", () => {
    const state = fold([request("local-1", "typed"), { type: "event", event: delta("hi") }]);
    expect(onlyTurn(state)).toMatchObject({ id: "t1", phase: "running" });
    expect(onlyTurn(state).user.text).toBe("typed");
    expect(state.activeTurnId).toBe("t1");
  });

  it("drops turn events that have no turn to go to", () => {
    const initial = createInitialState();
    expect(applyEvent(initial, { ...delta("hi"), turn_id: null })).toBe(initial);
  });

  it("counts a turn once even if turn.completed is delivered twice", () => {
    const state = live(completed(), completed());
    expect(state.totals).toMatchObject({ turns: 1, llm_calls: 2, tool_calls: 1, cache_write_tokens: 5 });
  });

  it("puts an error event on the live turn, or on the banner when there is none", () => {
    const error: AgentEvent = {
      seq: 0,
      ts: 0,
      turn_id: null,
      type: "error",
      code: "SESSION_BUSY",
      message: "Another reply is in progress.",
      retryable: true,
    };
    const onTurn = fold([request(), { type: "event", event: error }]);
    expect(onlyTurn(onTurn)).toMatchObject({
      phase: "failed",
      acknowledged: false,
      error: { code: "SESSION_BUSY", message: "Another reply is in progress.", retryable: true },
    });
    expect(onTurn.activeTurnId).toBeNull();
    expect(onTurn.banner).toBeNull();

    const orphan = applyEvent(createInitialState(), error);
    expect(orphan.banner).toMatchObject({ code: "SESSION_BUSY" });
    expect(reduce(orphan, { type: "banner.dismissed" }).banner).toBeNull();
  });
});

describe("request lifecycle", () => {
  it("shows the typed message at once and tracks the connection", () => {
    const pending = fold([request("local-1", "typed")]);
    expect(pending.connection).toBe("connecting");
    expect(onlyTurn(pending)).toMatchObject({
      id: "local-1",
      phase: "pending",
      acknowledged: false,
      user: { text: "typed" },
      request: { text: "typed", actionDecision: null },
    });

    const streaming = applyEvent(pending, started("typed"));
    expect(streaming.connection).toBe("streaming");
    expect(onlyTurn(streaming)).toMatchObject({ id: "t1", phase: "running", acknowledged: true });
    expect(onlyTurn(streaming).user.id).toBe("msg_user_t1");
    expect(onlyTurn(streaming).startedAt).toBe(1000);
  });

  it("fails the turn when the stream ends without turn.completed", () => {
    const state = reduce(live(delta("partial")), { type: "request.finished" });
    expect(state.connection).toBe("idle");
    expect(onlyTurn(state)).toMatchObject({ phase: "failed", error: STREAM_ENDED_ERROR });
    expect(onlyTurn(state).assistant).toMatchObject({ text: "partial", streaming: false });
  });

  it("leaves a completed turn alone when the stream then closes", () => {
    const done = live(completed());
    const state = reduce(done, { type: "request.finished" });
    expect(onlyTurn(state)).toBe(onlyTurn(done));
    expect(state.connection).toBe("idle");
  });

  it("attaches a transport failure to the live turn", () => {
    const error = { code: "NETWORK", message: "Could not reach the support service.", retryable: true };
    const state = fold([request(), { type: "request.failed", error }]);
    expect(state.connection).toBe("error");
    expect(onlyTurn(state)).toMatchObject({ phase: "failed", error });
    expect(state.banner).toBeNull();
  });

  it("shows a transport failure as a banner when no turn is live", () => {
    const error = { code: "NETWORK", message: "offline", retryable: true };
    expect(reduce(createInitialState(), { type: "request.failed", error }).banner).toEqual(error);
  });

  it("retrying drops a turn the server never saw, and keeps one it acknowledged", () => {
    const error = { code: "NETWORK", message: "offline", retryable: true };
    const unseen = fold([request("local-1"), { type: "request.failed", error }, request("local-2", "hello", "local-1")]);
    expect(unseen.turns.map((turn) => turn.id)).toEqual(["local-2"]);

    const seen = fold([
      request("local-1"),
      { type: "event", event: started() },
      { type: "request.failed", error },
      request("local-2", "hello", "t1"),
    ]);
    expect(seen.turns.map((turn) => [turn.id, turn.phase])).toEqual([
      ["t1", "failed"],
      ["local-2", "pending"],
    ]);
  });

  it("starting a request clears a stale banner", () => {
    const error = { code: "NETWORK", message: "offline", retryable: true };
    const state = fold([{ type: "request.failed", error }, request()]);
    expect(state.banner).toBeNull();
  });
});

describe("stopping a reply", () => {
  const stopped = () =>
    reduce(live(step("reason", "running"), delta("Half an ans")), { type: "request.aborted" });

  it("marks the turn interrupted at once", () => {
    const state = stopped();
    const turn = onlyTurn(state);
    expect(state.connection).toBe("idle");
    expect(state.activeTurnId).toBeNull();
    expect(turn.phase).toBe("interrupted");
    expect(turn.assistant).toMatchObject({ text: "Half an ans", streaming: false, interrupted: true });
    expect(turn.steps[0]?.status).toBe("skipped");
    expect(turn.totals).toBeNull();
    expect(state.totals.turns).toBe(0);
  });

  it("freezes the turn against stragglers from the closing stream", () => {
    const state = stopped();
    const after = fold(asActions([delta("wer that keeps going"), step("reason", "running"), step("verify", "running")]), state);
    expect(onlyTurn(after)).toBe(onlyTurn(state));
  });

  it("still accepts the final message and the trace, and counts the turn once", () => {
    const trace = { ...traceOf("policy_answer"), turn_id: "t1", status: "interrupted" as const, totals: TOTALS };
    const message = {
      ...started().user_message,
      id: "m1",
      role: "assistant" as const,
      text: "Half an",
      interrupted: true,
    };
    const after = fold(
      asActions([
        { ...BASE, type: "message.completed", message },
        { ...BASE, type: "trace", trace },
        completed("interrupted"),
      ]),
      stopped(),
    );
    const turn = onlyTurn(after);
    expect(turn.phase).toBe("interrupted");
    expect(turn.assistant).toMatchObject({ text: "Half an", interrupted: true });
    expect(turn.trace).toBe(trace);
    expect(turn.totals).toEqual(TOTALS);
    expect(after.totals).toMatchObject({ turns: 1, total_latency_ms: 1000 });

    // The same trace fetched again later must not count twice.
    const merged = reduce(after, { type: "traces.merged", traces: [trace] });
    expect(merged.totals.turns).toBe(1);
  });

  it("keeps a reply without text as no reply at all", () => {
    const state = fold([request(), { type: "event", event: started() }, { type: "request.aborted" }]);
    expect(onlyTurn(state)).toMatchObject({ phase: "interrupted", assistant: null });
  });

  it("fills in a stopped turn from a trace fetched afterwards", () => {
    const trace = { ...traceOf("tool_chain"), turn_id: "t1", status: "interrupted" as const };
    const merged = reduce(stopped(), { type: "traces.merged", traces: [trace] });
    const turn = onlyTurn(merged);
    expect(turn.trace).toBe(trace);
    expect(turn.totals).toEqual(trace.totals);
    expect(Object.keys(turn.tools)).toHaveLength(5);
    expect(turn.steps.filter((item) => item.callId !== null)).toHaveLength(5);
    expect(merged.totals).toMatchObject({ turns: 1, tool_calls: 5 });
  });

  it("ignores fetched traces for live turns, unknown turns, and turns that have one", () => {
    const running = live();
    const trace = { ...traceOf("policy_answer"), turn_id: "t1" };
    expect(reduce(running, { type: "traces.merged", traces: [trace] })).toBe(running);
    expect(reduce(running, { type: "traces.merged", traces: [{ ...trace, turn_id: "nope" }] })).toBe(running);
    const finished = replayFixture("policy_answer");
    expect(reduce(finished, { type: "traces.merged", traces: [traceOf("policy_answer")] })).toBe(finished);
  });
});

describe("restoring a session", () => {
  it("rebuilds turns, details, and totals from the snapshot and traces", () => {
    const snapshot = snapshotOf(["policy_answer", "tool_chain"]);
    const traces = [traceOf("policy_answer"), traceOf("tool_chain")];
    const state = reduce(createInitialState(), { type: "session.restored", snapshot, traces });

    expect(state.sessionId).toBe("sess_restored");
    expect(state.connection).toBe("idle");
    expect(state.totals).toBe(snapshot.totals);
    expect(state.customer?.name).toBe("Bob Tran");
    expect(state.turns.map((turn) => [turn.id, turn.phase])).toEqual([
      ["turn_policy_1", "completed"],
      ["turn_tools_1", "completed"],
    ]);

    const [policy, tools] = state.turns as [TurnView, TurnView];
    expect(policy.user.text).toBe("Can I get a refund three weeks after being charged?");
    expect(policy.assistant?.citations).toHaveLength(2);
    expect(policy.steps.map((item) => item.label)).toEqual(
      traceOf("policy_answer").spans.map((span) => span.label),
    );
    expect(policy.retrieval?.confidence.band).toBe("high");
    expect(policy.totals).toEqual(traceOf("policy_answer").totals);

    expect(Object.keys(tools.tools)).toEqual(["call_t1", "call_t2", "call_t3", "call_t4", "call_t5"]);
    expect(tools.steps.filter((item) => item.kind === "tool").map((item) => item.callId)).toEqual(
      Object.keys(tools.tools),
    );
    // The pending action goes back on the turn that proposed it, found by its tool output.
    expect(state.pendingAction).toEqual(snapshot.pending_action);
    expect(tools.proposals).toEqual([snapshot.pending_action]);
    expect(policy.proposals).toEqual([]);
  });

  it("restores notices and the degraded state from the trace of the last turn", () => {
    const snapshot = snapshotOf(["fallback_degraded"]);
    const state = reduce(createInitialState(), {
      type: "session.restored",
      snapshot,
      traces: [traceOf("fallback_degraded")],
    });
    expect(onlyTurn(state).notices.map((notice) => notice.title)).toEqual([
      "Model timed out",
      "Model rate limited",
    ]);
    expect(state.degraded?.to_target).toBe("degraded");
  });

  it("works from the transcript alone when no traces are stored", () => {
    const snapshot = snapshotOf(["policy_answer"]);
    const state = reduce(createInitialState(), { type: "session.restored", snapshot, traces: [] });
    expect(onlyTurn(state)).toMatchObject({ phase: "completed", trace: null, totals: null, steps: [] });
    expect(onlyTurn(state).assistant?.text).toContain("refunded in full within 30 days");
  });

  it("marks an interrupted reply and attaches tickets to the turn they were opened in", () => {
    const snapshot = snapshotOf(["policy_answer", "out_of_scope"]);
    snapshot.transcript = snapshot.transcript.map((message, index) =>
      index === 1 ? { ...message, interrupted: true } : message,
    );
    // Give the second turn a later start so the ticket has a turn to land on by time.
    const later = { ...traceOf("out_of_scope"), started_at: "2026-01-15T17:02:00Z" };
    snapshot.tickets.push({
      ticket_id: "NIM-7",
      reason: "customer_requested_human",
      summary: "Wants a person",
      priority: "normal",
      queue: "tier2",
      created_at: "2026-01-15T17:02:01Z",
    });
    const state = reduce(createInitialState(), { type: "session.restored", snapshot, traces: [later] });
    const [first, second] = state.turns as [TurnView, TurnView];
    expect(first.phase).toBe("interrupted");
    expect(first.assistant?.interrupted).toBe(true);
    expect(first.tickets).toEqual([]);
    expect(second.tickets.map((ticket) => ticket.ticket_id)).toEqual(["NIM-7"]);
  });

  it("turns a trace without transcript entries into a turn", () => {
    const snapshot = snapshotOf([]);
    const state = reduce(createInitialState(), {
      type: "session.restored",
      snapshot,
      traces: [traceOf("out_of_scope")],
    });
    expect(onlyTurn(state)).toMatchObject({
      id: "turn_scope_1",
      phase: "declined",
      user: { text: "What is the weather in Phoenix today?" },
    });
    expect(onlyTurn(state).assistant?.text).toContain("I can only help with Nimbus Cloud");
  });

  it("resets to a blank conversation", () => {
    expect(reduce(replayFixture("tool_chain"), { type: "session.reset" })).toEqual(createInitialState());
  });
});

describe("purity", () => {
  it("leaves untouched turns identical when a later turn changes", () => {
    const first = replayFixture("policy_answer");
    const second = fold([request("local-2", "next"), { type: "event", event: started("next", "t2") }], first);
    expect(second.turns[0]).toBe(first.turns[0]);
    const third = applyEvent(second, { ...delta("hi"), turn_id: "t2" });
    expect(third.turns[0]).toBe(first.turns[0]);
    expect(third.turns[1]).not.toBe(second.turns[1]);
  });
});
