import { afterEach, describe, expect, it, vi } from "vitest";

import { FIXTURES } from "@/contract/fixtures.generated";
import type {
  AgentEvent,
  ChaosFlags,
  ChatStreamRequest,
  EventOf,
  SessionSnapshot,
  Trace,
} from "@/contract/protocol";
import { contractErrors } from "@/contract/testing";
import { createApiClient, isAbortError } from "@/lib/api";
import { createInitialState } from "@/state/reducer";
import { asActions, fold } from "@/state/testing";

import { MockBackend } from "./backend";
import { NO_CHAOS } from "./config";
import { pickScenario } from "./scenarios";

function memoryStorage(): Pick<Storage, "getItem" | "setItem"> {
  const values = new Map<string, string>();
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => {
      values.set(key, value);
    },
  };
}

function setup(options: ConstructorParameters<typeof MockBackend>[0] = { speed: Infinity }) {
  const backend = new MockBackend(options);
  const api = createApiClient({ baseUrl: "http://mock.test", fetch: backend.fetch });
  const turn = async (request: ChatStreamRequest, signal?: AbortSignal): Promise<AgentEvent[]> => {
    const events: AgentEvent[] = [];
    await api.streamChat(request, { onEvent: (event) => events.push(event), signal });
    return events;
  };
  return { backend, api, turn };
}

function find<T extends AgentEvent["type"]>(events: AgentEvent[], type: T): EventOf<T> {
  const event = events.find((item) => item.type === type);
  if (!event) {
    throw new Error(`no ${type} event in the stream`);
  }
  return event as EventOf<T>;
}

function sessionIdOf(events: AgentEvent[]): string {
  return find(events, "session").session_id;
}

/** The ordering guarantees of docs/CONTRACT.md, plus schema validity of every event. */
function expectContractStream(events: AgentEvent[]): void {
  const types = events.map((event) => event.type);
  expect(types[0]).toBe("session");
  expect(types[1]).toBe("turn.started");
  expect(types.at(-1)).toBe("turn.completed");
  expect(types.at(-2)).toBe("trace");
  expect(types.filter((type) => type === "message.completed")).toHaveLength(1);
  expect(types.indexOf("message.completed")).toBeGreaterThan(types.lastIndexOf("message.delta"));

  const turnId = events[1]?.turn_id;
  expect(turnId).toBeTruthy();
  let text = "";
  events.forEach((event, index) => {
    expect(contractErrors("AgentEvent", event), `${event.type} at ${index}`).toEqual([]);
    expect(event.seq).toBe(index + 1);
    expect(event.turn_id).toBe(event.type === "session" ? null : turnId);
    if (event.type === "message.delta") {
      text = event.reset ? event.text : text + event.text;
    }
  });
  const completed = find(events, "message.completed").message;
  expect(completed.text).toBe(text);
  expect(completed.turn_id).toBe(turnId);

  const trace = find(events, "trace").trace;
  expect(trace.turn_id).toBe(turnId);
  expect(trace.session_id).toBe(sessionIdOf(events));
  expect(trace.status).toBe(find(events, "turn.completed").status);
  expect(trace.totals).toEqual(find(events, "turn.completed").totals);
}

afterEach(() => {
  vi.useRealTimers();
});

describe("scenario selection", () => {
  const idle = { pendingAction: null, chaos: NO_CHAOS };
  const pendingAction = find(FIXTURES.tool_chain, "action.proposed").action;

  it.each([
    ["Can I get a refund three weeks after being charged?", "policy_answer"],
    ["What does the Enterprise SLA cover?", "policy_answer"],
    ["I was charged twice this month. My email is bob@startup.example", "tool_chain"],
    ["Please cancel my subscription", "tool_chain"],
    ["What is the weather in Phoenix today?", "out_of_scope"],
    ["Tell me a joke", "out_of_scope"],
    ["How do I rotate my API keys?", "fallback_degraded"],
    ["I want to talk to a human", "handoff"],
    ["Can you escalate this to a supervisor?", "handoff"],
  ])("%s -> %s", (message, expected) => {
    expect(pickScenario({ message }, idle)).toBe(expected);
  });

  it("an explicit card decision wins over the wording", () => {
    const decide = (decision: "confirm" | "cancel") =>
      pickScenario(
        { message: "What is the weather?", action_decision: { action_id: pendingAction.action_id, decision } },
        { pendingAction, chaos: NO_CHAOS },
      );
    expect(decide("confirm")).toBe("action_confirm");
    expect(decide("cancel")).toBe("action_cancel");
  });

  it("a decision for an action that is not pending is reported as expired", () => {
    const request = { message: "Yes", action_decision: { action_id: "act_old", decision: "confirm" as const } };
    expect(pickScenario(request, idle)).toBe("action_expired");
    expect(pickScenario(request, { pendingAction, chaos: NO_CHAOS })).toBe("action_expired");
  });

  it("a spoken yes or no resolves a pending action, and means nothing without one", () => {
    expect(pickScenario({ message: "Yes, go ahead" }, { pendingAction, chaos: NO_CHAOS })).toBe("action_confirm");
    expect(pickScenario({ message: "no, cancel that" }, { pendingAction, chaos: NO_CHAOS })).toBe("action_cancel");
    expect(pickScenario({ message: "Yes, go ahead" }, idle)).toBe("policy_answer");
  });

  it("model and retrieval chaos force the degraded scenario", () => {
    for (const flag of ["llm_all_down", "llm_timeout", "llm_rate_limit", "llm_server_error", "retrieval_down"] as const) {
      const chaos: ChaosFlags = { ...NO_CHAOS, [flag]: true };
      expect(pickScenario({ message: "Can I get a refund?" }, { pendingAction: null, chaos }), flag).toBe(
        "fallback_degraded",
      );
    }
  });

  it("a tool that always fails changes the account scenario only", () => {
    const chaos: ChaosFlags = { ...NO_CHAOS, tool_failure: "always" };
    expect(pickScenario({ message: "My email is bob@startup.example" }, { pendingAction: null, chaos })).toBe(
      "tool_failure",
    );
    expect(pickScenario({ message: "Can I get a refund?" }, { pendingAction: null, chaos })).toBe("policy_answer");
  });
});

describe("REST endpoints", () => {
  it("serves the demo accounts and capabilities", async () => {
    const config = await setup().api.getConfig();
    expect(contractErrors("ConfigResponse", config)).toEqual([]);
    expect(config.chaos_enabled).toBe(true);
    expect(config.demo_accounts.map((account) => [account.email, account.tier, account.pin_hint])).toEqual([
      ["alice@acme.example", "enterprise", "PIN ends 42"],
      ["bob@startup.example", "pro", "PIN ends 17"],
      ["carol@freelance.example", "free", "PIN ends 88"],
      ["dan@pastdue.example", "pro", "PIN ends 05"],
      ["erin@globex.example", "enterprise", "PIN ends 60"],
      ["frank@studio.example", "pro", "PIN ends 31"],
    ]);
  });

  it("creates sessions and answers 404 for unknown ones", async () => {
    const { api } = setup();
    const created = await api.createSession();
    expect(contractErrors("SessionSnapshot", created)).toEqual([]);
    expect(await api.getSession(created.session_id)).toEqual(created);
    expect(await api.getSession("sess_nope")).toBeNull();
    await expect(api.getTraces("sess_nope")).rejects.toMatchObject({ code: "SESSION_NOT_FOUND", status: 404 });
    await expect(api.setChaos("sess_nope", NO_CHAOS)).rejects.toMatchObject({ status: 404 });
    expect(await api.interrupt(created.session_id, {})).toEqual({ interrupted: false });
  });

  it("rejects an empty or oversized message like the real API", async () => {
    const { turn } = setup();
    await expect(turn({ message: "" })).rejects.toMatchObject({ code: "INVALID_REQUEST", status: 422 });
    await expect(turn({ message: "x".repeat(4001) })).rejects.toMatchObject({ status: 422 });
  });
});

describe("replayed fixtures", () => {
  it("adapts a fixture to the live session and the typed message", async () => {
    const { turn, api } = setup();
    const events = await turn({ message: "Can I get a refund after three weeks?" });
    expectContractStream(events);

    const sessionId = sessionIdOf(events);
    expect(sessionId).toMatch(/^sess_mock_/);
    expect(find(events, "session").resumed).toBe(false);
    expect(find(events, "turn.started").user_message.text).toBe("Can I get a refund after three weeks?");
    expect(find(events, "trace").trace.user_text).toBe("Can I get a refund after three weeks?");
    // Nothing of the recorded session leaks into the live one.
    expect(JSON.stringify(events)).not.toMatch(/sess_demo_policy|turn_policy_1|msg_policy_1/);
    // Same events as the recording, minus nothing.
    expect(events.map((event) => event.type)).toEqual(FIXTURES.policy_answer.map((event) => event.type));

    const snapshot = await api.getSession(sessionId);
    expect(contractErrors("SessionSnapshot", snapshot)).toEqual([]);
    expect(snapshot?.transcript.map((message) => message.role)).toEqual(["user", "assistant"]);
    expect(snapshot?.turn_count).toBe(1);
    expect(snapshot?.totals).toMatchObject({ turns: 1, llm_calls: 3 });
    const traces = await api.getTraces(sessionId);
    expect(traces).toHaveLength(1);
    expect(contractErrors("Trace", traces[0])).toEqual([]);
  });

  it("moves recorded timestamps to the present", async () => {
    const now = Date.parse("2026-12-02T10:00:00Z");
    const { turn } = setup({ speed: Infinity, now: () => now });
    const events = await turn({ message: "I was charged twice. My email is bob@startup.example" });
    const action = find(events, "action.proposed").action;
    expect(Date.parse(action.created_at)).toBeGreaterThanOrEqual(now);
    expect(Date.parse(action.expires_at ?? "")).toBeGreaterThan(now + 9 * 60_000);
    expect(events.every((event) => event.ts === now)).toBe(true);
  });

  it("keeps a multi-turn session coherent", async () => {
    const { turn, api } = setup();
    const first = await turn({ message: "What is the weather?" });
    const sessionId = sessionIdOf(first);
    const second = await turn({ session_id: sessionId, message: "I was charged twice. My email is bob@startup.example" });
    const third = await turn({ session_id: sessionId, message: "Can I get a refund after three weeks?" });
    [first, second, third].forEach(expectContractStream);

    expect(find(second, "session")).toMatchObject({ session_id: sessionId, resumed: true, customer: null });
    expect(find(third, "session").customer?.name).toBe("Bob Tran");
    expect(new Set([first, second, third].map((events) => events[1]?.turn_id)).size).toBe(3);
    expect(find(second, "action.proposed").action.proposed_turn).toBe(2);

    const snapshot = await api.getSession(sessionId);
    expect(snapshot?.transcript).toHaveLength(6);
    expect(snapshot?.turn_count).toBe(3);
    expect(snapshot?.customer?.subscription_status).toBe("active");
    expect(snapshot?.pending_action?.action_id).toBe(find(second, "action.proposed").action.action_id);
    expect((await api.getTraces(sessionId)).map((trace) => trace.status)).toEqual([
      "declined",
      "completed",
      "completed",
    ]);

    // The whole conversation folds into a consistent view.
    const view = fold(asActions([...first, ...second, ...third]), createInitialState());
    expect(view.turns.map((item) => item.phase)).toEqual(["declined", "completed", "completed"]);
    expect(view.totals.turns).toBe(3);
  });
});

describe("scripted flows", () => {
  async function withPendingRefund() {
    const context = setup();
    const proposed = await context.turn({ message: "I was charged twice. My email is bob@startup.example" });
    return { ...context, sessionId: sessionIdOf(proposed), action: find(proposed, "action.proposed").action };
  }

  it("confirm: runs the action and returns a receipt", async () => {
    const { turn, api, sessionId, action } = await withPendingRefund();
    const events = await turn({
      session_id: sessionId,
      message: "Yes, go ahead.",
      action_decision: { action_id: action.action_id, decision: "confirm" },
    });
    expectContractStream(events);
    const result = find(events, "action.result");
    expect(result).toMatchObject({ action_id: action.action_id, action: "issue_refund", status: "executed" });
    expect(result.receipt).toMatchObject({ charge_id: "ch_80012", amount_usd: 588 });
    expect(find(events, "message.completed").message.text).toContain("$588.00");
    expect(find(events, "tool.finished").record).toMatchObject({ name: "execute_action", status: "ok" });
    expect((await api.getSession(sessionId))?.pending_action).toBeNull();
  });

  it("cancel: resolves the action without side effects", async () => {
    const { turn, api, sessionId, action } = await withPendingRefund();
    const events = await turn({
      session_id: sessionId,
      message: "No, cancel that.",
      action_decision: { action_id: action.action_id, decision: "cancel" },
    });
    expectContractStream(events);
    expect(find(events, "action.result")).toMatchObject({ status: "cancelled", receipt: null });
    expect(events.some((event) => event.type === "tool.started")).toBe(false);
    expect((await api.getSession(sessionId))?.pending_action).toBeNull();
  });

  it("a decision can be used only once", async () => {
    const { turn, sessionId, action } = await withPendingRefund();
    const decision = { action_id: action.action_id, decision: "confirm" as const };
    await turn({ session_id: sessionId, message: "Yes", action_decision: decision });
    const again = await turn({ session_id: sessionId, message: "Yes", action_decision: decision });
    expectContractStream(again);
    expect(find(again, "action.result")).toMatchObject({ action_id: action.action_id, status: "expired" });
  });

  it("handoff: opens a ticket and ends the turn escalated", async () => {
    const { turn, api } = setup();
    const events = await turn({ message: "I want to talk to a human" });
    expectContractStream(events);
    const ticket = find(events, "escalation").ticket;
    expect(find(events, "turn.completed").status).toBe("escalated");
    expect(find(events, "message.completed").message.text).toContain(ticket.ticket_id);
    expect((await api.getSession(sessionIdOf(events)))?.tickets).toEqual([ticket]);
  });

  it("tool failure: exhausts retries and degrades with a notice", async () => {
    const { turn, api } = setup();
    const session = await api.createSession();
    await api.setChaos(session.session_id, { ...NO_CHAOS, tool_failure: "always" });
    const events = await turn({ session_id: session.session_id, message: "My email is bob@startup.example" });
    expectContractStream(events);
    expect(find(events, "tool.finished").record).toMatchObject({
      status: "error",
      attempts: 3,
      error: { code: "UPSTREAM_TIMEOUT", retryable: true },
    });
    expect(events.filter((event) => event.type === "tool.started").map((event) => (event as EventOf<"tool.started">).attempt)).toEqual([1, 2, 3]);
    expect(find(events, "fallback").record).toMatchObject({ reason: "tool_failure", to_target: "degraded" });
    expect(find(events, "trace").trace.fallbacks).toHaveLength(1);
  });
});

describe("chaos flags", () => {
  it("stores flags on the session, applies them to the next turn, then resets", async () => {
    const { turn, api } = setup();
    const session = await api.createSession();
    const stored = await api.setChaos(session.session_id, { ...NO_CHAOS, llm_all_down: true });
    expect(stored.llm_all_down).toBe(true);

    const degraded = await turn({ session_id: session.session_id, message: "Can I get a refund?" });
    expect(degraded.filter((event) => event.type === "fallback")).toHaveLength(2);
    expect((await api.getSession(session.session_id))?.chaos).toEqual(NO_CHAOS);

    const recovered = await turn({ session_id: session.session_id, message: "Can I get a refund?" });
    expect(recovered.some((event) => event.type === "fallback")).toBe(false);
  });

  it("keeps sticky flags across turns", async () => {
    const { turn, api } = setup();
    const session = await api.createSession();
    await api.setChaos(session.session_id, { ...NO_CHAOS, llm_timeout: true, sticky: true });
    await turn({ session_id: session.session_id, message: "Can I get a refund?" });
    const second = await turn({ session_id: session.session_id, message: "Can I get a refund?" });
    expect(second.some((event) => event.type === "fallback")).toBe(true);
    expect((await api.getSession(session.session_id))?.chaos.llm_timeout).toBe(true);
  });

  it("accepts flags for a single turn in the chat request", async () => {
    const { turn } = setup();
    const events = await turn({ message: "Can I get a refund?", chaos: { ...NO_CHAOS, retrieval_down: true } });
    expect(events.some((event) => event.type === "fallback")).toBe(true);
  });

  it("tool_failure once: the first call is retried and succeeds", async () => {
    const { turn } = setup();
    const events = await turn({
      message: "My email is bob@startup.example",
      chaos: { ...NO_CHAOS, tool_failure: "once" },
    });
    expectContractStream(events);
    const attempts = events
      .filter((event): event is EventOf<"tool.started"> => event.type === "tool.started")
      .filter((event) => event.call_id === "call_t1")
      .map((event) => event.attempt);
    expect(attempts).toEqual([1, 2]);
    expect(find(events, "fallback").record).toMatchObject({ from_target: "verify_identity", to_target: "retry", user_notice: null });
    const finished = events.filter((event): event is EventOf<"tool.finished"> => event.type === "tool.finished");
    expect(finished.map((event) => event.record.attempts)).toEqual([2, 1, 1, 1, 1]);
    expect(find(events, "trace").trace.tool_calls[0]?.attempts).toBe(2);
  });

  it("tool_failure once honours the target tool", async () => {
    const { turn } = setup();
    const events = await turn({
      message: "My email is bob@startup.example",
      chaos: { ...NO_CHAOS, tool_failure: "once", tool_failure_target: "get_subscription" },
    });
    const finished = events.filter((event): event is EventOf<"tool.finished"> => event.type === "tool.finished");
    expect(finished.map((event) => event.record.attempts)).toEqual([1, 2, 1, 1, 1]);
  });

  it("tool_slow_ms adds latency to tool calls", async () => {
    const { turn } = setup();
    const events = await turn({
      message: "My email is bob@startup.example",
      chaos: { ...NO_CHAOS, tool_slow_ms: 1000 },
    });
    const finished = events.filter((event): event is EventOf<"tool.finished"> => event.type === "tool.finished");
    expect(finished.map((event) => event.record.latency_ms)).toEqual([1420, 1380, 1350, 1060, 1240]);
  });
});

describe("pacing", () => {
  it("replays with the gaps recorded in the fixture", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(Date.parse("2026-12-02T10:00:00Z"));
    const { api } = setup({ speed: 1, now: () => Date.now() });
    const arrivals: number[] = [];
    const startedAt = Date.now();
    const done = api.streamChat(
      { message: "What is the weather?" },
      { onEvent: () => arrivals.push(Date.now() - startedAt) },
    );
    await vi.advanceTimersByTimeAsync(5000);
    await done;

    const recorded = FIXTURES.out_of_scope;
    const origin = recorded[0]?.ts ?? 0;
    expect(arrivals).toEqual(recorded.map((event) => event.ts - origin));
  });

  it("scales the gaps by the playback speed", async () => {
    vi.useFakeTimers();
    const { api } = setup({ speed: 4, now: () => Date.now() });
    let count = 0;
    const done = api.streamChat({ message: "What is the weather?" }, { onEvent: () => (count += 1) });
    // The recording spans 440 ms. At four times the speed it needs 110 ms.
    await vi.advanceTimersByTimeAsync(100);
    expect(count).toBeLessThan(FIXTURES.out_of_scope.length);
    await vi.advanceTimersByTimeAsync(15);
    await done;
    expect(count).toBe(FIXTURES.out_of_scope.length);
  });
});

describe("stopping a turn", () => {
  async function startToolChain(api: ReturnType<typeof setup>["api"], signal?: AbortSignal) {
    const events: AgentEvent[] = [];
    const done = api
      .streamChat(
        { message: "I was charged twice. My email is bob@startup.example" },
        { onEvent: (event) => events.push(event), signal },
      )
      .catch((error: unknown) => error);
    // 2.25 seconds in: all five tools are done and the reply is partly streamed.
    await vi.advanceTimersByTimeAsync(2250);
    return { events, done };
  }

  it("the interrupt endpoint ends the stream gracefully with what was heard", async () => {
    vi.useFakeTimers();
    const { api } = setup({ speed: 1, now: () => Date.now() });
    const { events, done } = await startToolChain(api);
    const sessionId = sessionIdOf(events);
    const turnId = events[1]?.turn_id ?? "";
    expect(events.at(-1)?.type).toBe("message.delta");

    const response = await api.interrupt(sessionId, { turn_id: turnId, heard_text: "Thanks Bob" });
    expect(response).toEqual({ interrupted: true });
    await vi.advanceTimersByTimeAsync(10);
    expect(await done).toBeUndefined();

    expect(events.slice(-3).map((event) => event.type)).toEqual(["message.completed", "trace", "turn.completed"]);
    events.forEach((event) => expect(contractErrors("AgentEvent", event)).toEqual([]));
    expect(find(events, "message.completed").message).toMatchObject({ text: "Thanks Bob", interrupted: true });
    expect(find(events, "turn.completed").status).toBe("interrupted");
    const trace: Trace = find(events, "trace").trace;
    expect(trace).toMatchObject({ status: "interrupted", assistant_text: "Thanks Bob" });
    expect(trace.tool_calls).toHaveLength(5);

    const snapshot = (await api.getSession(sessionId)) as SessionSnapshot;
    expect(snapshot.transcript.at(-1)).toMatchObject({ role: "assistant", text: "Thanks Bob", interrupted: true });
    expect(await api.interrupt(sessionId, {})).toEqual({ interrupted: false });
  });

  it("ignores an interrupt aimed at a different turn", async () => {
    vi.useFakeTimers();
    const { api } = setup({ speed: 1, now: () => Date.now() });
    const { events, done } = await startToolChain(api);
    expect(await api.interrupt(sessionIdOf(events), { turn_id: "turn_other" })).toEqual({ interrupted: false });
    await vi.advanceTimersByTimeAsync(5000);
    await done;
    expect(find(events, "turn.completed").status).toBe("completed");
  });

  it("aborting the request stores the partial reply as interrupted", async () => {
    vi.useFakeTimers();
    const { api } = setup({ speed: 1, now: () => Date.now() });
    const controller = new AbortController();
    const { events, done } = await startToolChain(api, controller.signal);
    const partial = events
      .filter((event): event is EventOf<"message.delta"> => event.type === "message.delta")
      .map((event) => event.text)
      .join("");
    expect(partial.length).toBeGreaterThan(0);

    controller.abort();
    await vi.advanceTimersByTimeAsync(10);
    expect(isAbortError(await done)).toBe(true);
    expect(events.some((event) => event.type === "turn.completed")).toBe(false);

    const sessionId = sessionIdOf(events);
    const snapshot = (await api.getSession(sessionId)) as SessionSnapshot;
    expect(snapshot.transcript.at(-1)).toMatchObject({ text: partial, interrupted: true });
    const traces = await api.getTraces(sessionId);
    expect(traces.map((trace) => trace.status)).toEqual(["interrupted"]);
    expect(snapshot.totals.turns).toBe(1);

    // The session is free again for the next turn.
    const next: AgentEvent[] = [];
    const following = api.streamChat({ session_id: sessionId, message: "What is the weather?" }, { onEvent: (event) => next.push(event) });
    await vi.advanceTimersByTimeAsync(1000);
    await following;
    expect(find(next, "turn.completed").status).toBe("declined");
  });

  it("refuses a second turn while one is running on the same session", async () => {
    vi.useFakeTimers();
    const { api } = setup({ speed: 1, now: () => Date.now() });
    const { events, done } = await startToolChain(api);
    const busy: AgentEvent[] = [];
    await api.streamChat({ session_id: sessionIdOf(events), message: "hello?" }, { onEvent: (event) => busy.push(event) });
    expect(busy.map((event) => event.type)).toEqual(["session", "error"]);
    expect(find(busy, "error")).toMatchObject({ code: "SESSION_BUSY", retryable: true });
    await vi.advanceTimersByTimeAsync(5000);
    await done;
  });
});

describe("persistence", () => {
  it("restores sessions and traces from storage after a reload", async () => {
    const storage = memoryStorage();
    const before = setup({ speed: Infinity, storage });
    const events = await before.turn({ message: "I was charged twice. My email is bob@startup.example" });
    const sessionId = sessionIdOf(events);

    const after = setup({ speed: Infinity, storage });
    const snapshot = await after.api.getSession(sessionId);
    expect(snapshot?.transcript).toHaveLength(2);
    expect(snapshot?.customer?.name).toBe("Bob Tran");
    expect(snapshot?.pending_action).not.toBeNull();
    expect(await after.api.getTraces(sessionId)).toHaveLength(1);
  });

  it("works when storage is unreadable", async () => {
    const storage = {
      getItem: () => "{not json",
      setItem: () => {
        throw new Error("quota exceeded");
      },
    };
    const { turn } = setup({ speed: Infinity, storage });
    expectContractStream(await turn({ message: "What is the weather?" }));
  });
});
