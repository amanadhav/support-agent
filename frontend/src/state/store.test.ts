import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentEvent, ChatStreamRequest } from "@/contract/protocol";
import { ApiError, createApiClient, type ApiClient, type StreamHandlers } from "@/lib/api";
import { createMemoryStorage, STORAGE_KEYS, type KeyValueStore } from "@/lib/storage";
import { MockBackend } from "@/mock/backend";

import { createChatStore, DEFAULT_CHAOS, selectIsBusy, type ChatDeps } from "./store";
import type { TurnView } from "./types";

const ACCOUNT_MESSAGE = "I was charged twice. My email is bob@startup.example";

interface Harness {
  store: ReturnType<typeof createChatStore>;
  api: ApiClient;
  storage: KeyValueStore;
  requests: ChatStreamRequest[];
}

function harness(
  options: {
    speed?: number;
    storage?: KeyValueStore;
    backend?: MockBackend;
    overrides?: Partial<ApiClient>;
    deps?: Partial<ChatDeps>;
  } = {},
): Harness & { backend: MockBackend } {
  const backend =
    options.backend ?? new MockBackend({ speed: options.speed ?? Infinity, now: () => Date.now() });
  const real = createApiClient({ baseUrl: "http://mock.test", fetch: backend.fetch });
  const requests: ChatStreamRequest[] = [];
  const api: ApiClient = {
    ...real,
    streamChat: (request, handlers) => {
      requests.push(request);
      return real.streamChat(request, handlers);
    },
    ...options.overrides,
  };
  const storage = options.storage ?? createMemoryStorage();
  let counter = 0;
  const store = createChatStore({
    api,
    storage,
    newId: () => String((counter += 1)),
    stopGraceMs: 200,
    ...options.deps,
  });
  return { store, api, storage, requests, backend };
}

function turns(h: Harness): TurnView[] {
  return h.store.getState().conversation.turns;
}

function lastTurn(h: Harness): TurnView {
  const turn = turns(h).at(-1);
  if (!turn) {
    throw new Error("no turns");
  }
  return turn;
}

afterEach(() => {
  vi.useRealTimers();
});

describe("init", () => {
  it("loads the configuration and starts blank without a stored session", async () => {
    const h = harness();
    expect(h.store.getState().boot).toBe("idle");
    await h.store.getState().init();
    const state = h.store.getState();
    expect(state.boot).toBe("ready");
    expect(state.config?.demo_accounts).toHaveLength(6);
    expect(state.configError).toBeNull();
    expect(state.conversation.turns).toEqual([]);
  });

  it("boots only once even when called twice", async () => {
    const getConfig = vi.fn(async () => {
      throw new ApiError("NETWORK", "offline");
    });
    const h = harness({ overrides: { getConfig } });
    await Promise.all([h.store.getState().init(), h.store.getState().init()]);
    expect(getConfig).toHaveBeenCalledTimes(1);
  });

  it("restores the stored session after a reload", async () => {
    const first = harness();
    await first.store.getState().send("What is the weather?");
    await first.store.getState().send(ACCOUNT_MESSAGE);
    const sessionId = first.store.getState().conversation.sessionId;
    expect(first.storage.get(STORAGE_KEYS.sessionId)).toBe(sessionId);

    const reloaded = harness({ backend: first.backend, storage: first.storage });
    await reloaded.store.getState().init();
    const { conversation } = reloaded.store.getState();
    expect(conversation.sessionId).toBe(sessionId);
    expect(conversation.turns.map((turn) => turn.phase)).toEqual(["declined", "completed"]);
    expect(conversation.turns[1]?.user.text).toBe(ACCOUNT_MESSAGE);
    expect(conversation.turns[1]?.trace?.tool_calls).toHaveLength(5);
    expect(conversation.turns[1]?.proposals).toHaveLength(1);
    expect(conversation.customer?.name).toBe("Bob Tran");
    expect(conversation.pendingAction).not.toBeNull();
    expect(conversation.totals.turns).toBe(2);

    // The restored session keeps going on the same server session.
    await reloaded.store.getState().send("Can I get a refund after three weeks?");
    expect(reloaded.requests.at(-1)?.session_id).toBe(sessionId);
    expect(reloaded.store.getState().conversation.turns).toHaveLength(3);
  });

  it("forgets a stored session the server no longer knows", async () => {
    const storage = createMemoryStorage({ [STORAGE_KEYS.sessionId]: "sess_expired" });
    const h = harness({ storage });
    await h.store.getState().init();
    expect(storage.get(STORAGE_KEYS.sessionId)).toBeNull();
    expect(h.store.getState().conversation.sessionId).toBeNull();
  });

  it("stays usable when the backend is unreachable, and keeps the session id for later", async () => {
    const offline = async () => {
      throw new ApiError("NETWORK", "Could not reach the support service.");
    };
    const storage = createMemoryStorage({ [STORAGE_KEYS.sessionId]: "sess_kept" });
    const h = harness({ storage, overrides: { getConfig: offline, getSession: offline } });
    await h.store.getState().init();
    const state = h.store.getState();
    expect(state.boot).toBe("ready");
    expect(state.config).toBeNull();
    expect(state.configError).toBe("Could not reach the support service.");
    expect(storage.get(STORAGE_KEYS.sessionId)).toBe("sess_kept");
  });

  it("restores from the transcript when the traces cannot be loaded", async () => {
    const first = harness();
    await first.store.getState().send("What is the weather?");
    const reloaded = harness({
      backend: first.backend,
      storage: first.storage,
      overrides: {
        getTraces: async () => {
          throw new ApiError("INTERNAL", "trace store down", 500);
        },
      },
    });
    await reloaded.store.getState().init();
    expect(lastTurn(reloaded)).toMatchObject({ phase: "completed", trace: null });
    expect(lastTurn(reloaded).assistant?.text).toContain("I can only help with Nimbus Cloud");
  });

  it("decides the drawer start state from the stored preference and the viewport", async () => {
    const calls: Array<boolean | null> = [];
    const wide = harness({
      deps: {
        drawerStartsOpen: (preference) => {
          calls.push(preference);
          return preference ?? true;
        },
      },
    });
    await wide.store.getState().init();
    expect(wide.store.getState().drawer.open).toBe(true);

    const closedBefore = harness({
      storage: createMemoryStorage({ [STORAGE_KEYS.drawerOpen]: "0" }),
      deps: { drawerStartsOpen: (preference) => preference ?? true },
    });
    await closedBefore.store.getState().init();
    expect(closedBefore.store.getState().drawer.open).toBe(false);
    expect(calls).toEqual([null]);
  });
});

describe("send", () => {
  it("runs a turn end to end and remembers the session", async () => {
    const h = harness();
    await h.store.getState().send("  Can I get a refund after three weeks?  ");
    const state = h.store.getState();
    const turn = lastTurn(h);

    expect(h.requests).toHaveLength(1);
    expect(h.requests[0]).toMatchObject({
      session_id: null,
      message: "Can I get a refund after three weeks?",
      channel: "chat",
      client_message_id: "local:1",
      action_decision: null,
    });
    expect(state.conversation.connection).toBe("idle");
    expect(selectIsBusy(state)).toBe(false);
    expect(turn.phase).toBe("completed");
    expect(turn.user.text).toBe("Can I get a refund after three weeks?");
    expect(turn.assistant?.citations).toHaveLength(2);
    expect(turn.trace).not.toBeNull();
    expect(h.storage.get(STORAGE_KEYS.sessionId)).toBe(state.conversation.sessionId);

    await h.store.getState().send("What is the weather?");
    expect(h.requests[1]?.session_id).toBe(state.conversation.sessionId);
    expect(h.store.getState().conversation.totals.turns).toBe(2);
  });

  it("ignores empty and oversized messages", async () => {
    const h = harness();
    await h.store.getState().send("   ");
    await h.store.getState().send("x".repeat(4001));
    expect(h.requests).toHaveLength(0);
    expect(turns(h)).toEqual([]);
  });

  it("does not start a second turn while one is streaming", async () => {
    vi.useFakeTimers();
    const h = harness({ speed: 1 });
    const first = h.store.getState().send("What is the weather?");
    await vi.advanceTimersByTimeAsync(100);
    expect(selectIsBusy(h.store.getState())).toBe(true);
    await h.store.getState().send("Second message");
    expect(h.requests).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1000);
    await first;
    expect(turns(h)).toHaveLength(1);
  });

  it("never reports a stopped request as a failure, whatever error the fetch ends with", async () => {
    const h = harness();
    h.api.streamChat = (request, handlers) =>
      new Promise<void>((_, reject) => {
        h.requests.push(request);
        handlers.signal?.addEventListener("abort", () =>
          reject(new ApiError("NETWORK", "Could not reach the support service.")),
        );
      });
    h.api.interrupt = async () => ({ interrupted: false });
    const sending = h.store.getState().send("Can I get a refund?");
    await vi.waitFor(() => expect(h.requests).toHaveLength(1));
    await h.store.getState().stop();
    await sending;
    expect(lastTurn(h)).toMatchObject({ phase: "interrupted", error: null });
    expect(h.store.getState().conversation.banner).toBeNull();
  });

  it("surfaces a transport failure on the turn and lets the customer retry", async () => {
    let fail = true;
    const h = harness();
    const working = h.api.streamChat;
    h.api.streamChat = async (request, handlers) => {
      h.requests.push(request);
      if (fail) {
        throw new ApiError("NETWORK", "Could not reach the support service.");
      }
      return working(request, handlers);
    };
    await h.store.getState().send("Can I get a refund?");
    expect(lastTurn(h)).toMatchObject({
      phase: "failed",
      acknowledged: false,
      error: { code: "NETWORK", message: "Could not reach the support service.", retryable: true },
    });
    expect(h.store.getState().conversation.connection).toBe("error");

    fail = false;
    await h.store.getState().retry(lastTurn(h).id);
    expect(turns(h)).toHaveLength(1);
    expect(lastTurn(h)).toMatchObject({ phase: "completed", user: { text: "Can I get a refund?" } });
    expect(h.store.getState().conversation.connection).toBe("idle");
  });

  it("maps an unexpected exception to a retryable client error", async () => {
    const h = harness({
      overrides: {
        streamChat: async () => {
          throw new RangeError("boom");
        },
      },
    });
    await h.store.getState().send("hello");
    expect(lastTurn(h).error).toEqual({
      code: "CLIENT_ERROR",
      message: "Something went wrong while handling the reply.",
      retryable: true,
    });
  });

  it("fails the turn when the stream closes without completing it", async () => {
    const h = harness({
      overrides: {
        streamChat: async (_request: ChatStreamRequest, handlers: StreamHandlers) => {
          handlers.onEvent({ seq: 1, ts: 1, turn_id: null, type: "session", session_id: "s1", channel: "chat", customer: null, resumed: false });
        },
      },
    });
    await h.store.getState().send("hello");
    expect(lastTurn(h)).toMatchObject({ phase: "failed", error: { code: "STREAM_ENDED" } });
  });

  it("reports skipped frames to the injected hook", async () => {
    const skipped: string[] = [];
    const h = harness({
      deps: { onSkipped: (reason) => skipped.push(reason) },
      overrides: {
        streamChat: async (_request: ChatStreamRequest, handlers: StreamHandlers) => {
          handlers.onSkipped?.('unknown event type "tool.exploded"');
        },
      },
    });
    await h.store.getState().send("hello");
    expect(skipped).toEqual(['unknown event type "tool.exploded"']);
  });
});

describe("action decisions", () => {
  it("confirm sends the decision in the next request and records the receipt", async () => {
    const h = harness();
    await h.store.getState().send(ACCOUNT_MESSAGE);
    const action = h.store.getState().conversation.pendingAction;
    expect(action).not.toBeNull();
    if (!action) {
      return;
    }
    await h.store.getState().decide(action, "confirm");

    expect(h.requests[1]).toMatchObject({
      message: "Yes, go ahead.",
      action_decision: { action_id: action.action_id, decision: "confirm" },
    });
    const { conversation } = h.store.getState();
    expect(conversation.pendingAction).toBeNull();
    expect(conversation.resolvedActions[action.action_id]).toMatchObject({ status: "executed" });
    expect(lastTurn(h).actionResults[0]?.receipt).toMatchObject({ amount_usd: 588 });
    expect(lastTurn(h).request.actionDecision).toEqual({ action_id: action.action_id, decision: "confirm" });
  });

  it("cancel resolves the action as cancelled", async () => {
    const h = harness();
    await h.store.getState().send(ACCOUNT_MESSAGE);
    const action = h.store.getState().conversation.pendingAction;
    if (!action) {
      throw new Error("expected a pending action");
    }
    await h.store.getState().decide(action, "cancel");
    expect(h.requests[1]?.message).toBe("No, cancel that.");
    expect(h.store.getState().conversation.resolvedActions[action.action_id]?.status).toBe("cancelled");
  });
});

describe("stop", () => {
  it("interrupts the reply at once and settles with the server's final state", async () => {
    vi.useFakeTimers();
    const h = harness({ speed: 1 });
    const sending = h.store.getState().send(ACCOUNT_MESSAGE);
    await vi.advanceTimersByTimeAsync(2250);
    const heard = lastTurn(h).assistant?.text ?? "";
    expect(heard.length).toBeGreaterThan(0);
    expect(selectIsBusy(h.store.getState())).toBe(true);

    const stopping = h.store.getState().stop();
    // Synchronously after the click: no waiting on the network.
    expect(lastTurn(h)).toMatchObject({ phase: "interrupted" });
    expect(lastTurn(h).assistant).toMatchObject({ text: heard, interrupted: true, streaming: false });
    expect(selectIsBusy(h.store.getState())).toBe(false);

    await vi.advanceTimersByTimeAsync(500);
    await stopping;
    await sending;

    const turn = lastTurn(h);
    expect(turn.phase).toBe("interrupted");
    expect(turn.assistant).toMatchObject({ text: heard, interrupted: true });
    expect(turn.trace?.status).toBe("interrupted");
    expect(turn.totals).not.toBeNull();
    expect(h.store.getState().conversation.totals.turns).toBe(1);
    expect(h.store.getState().conversation.connection).toBe("idle");
    expect(h.store.getState().conversation.banner).toBeNull();

    // The conversation continues normally afterwards.
    const next = h.store.getState().send("What is the weather?");
    await vi.advanceTimersByTimeAsync(1000);
    await next;
    expect(turns(h).map((item) => item.phase)).toEqual(["interrupted", "declined"]);
  });

  it("aborts the request when the server does not close the stream in time", async () => {
    vi.useFakeTimers();
    let aborted = false;
    const interrupt = vi.fn(async () => ({ interrupted: true }));
    const h = harness({
      overrides: {
        interrupt,
        getTraces: async () => [],
        streamChat: (_request: ChatStreamRequest, handlers: StreamHandlers) =>
          new Promise<void>((_resolve, reject) => {
            const base = { seq: 1, ts: 1, turn_id: "t1" };
            handlers.onEvent({ ...base, turn_id: null, type: "session", session_id: "s1", channel: "chat", customer: null, resumed: false });
            handlers.onEvent({
              ...base,
              type: "turn.started",
              channel: "chat",
              user_message: { id: "u1", role: "user", text: "hello", channel: "chat", turn_id: "t1", created_at: "2026-01-15T17:00:00Z", interrupted: false, citations: [] },
            });
            handlers.onEvent({ ...base, type: "message.delta", message_id: "m1", text: "Partial", reset: false });
            handlers.signal?.addEventListener("abort", () => {
              aborted = true;
              reject(new DOMException("The operation was aborted.", "AbortError"));
            });
          }),
      },
    });
    const sending = h.store.getState().send("hello");
    await vi.advanceTimersByTimeAsync(10);
    const stopping = h.store.getState().stop();
    expect(interrupt).toHaveBeenCalledWith("s1", { turn_id: "t1", heard_text: "Partial" });
    await vi.advanceTimersByTimeAsync(199);
    expect(aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(2);
    await stopping;
    await sending;
    expect(aborted).toBe(true);
    expect(lastTurn(h)).toMatchObject({ phase: "interrupted", error: null });
    expect(h.store.getState().conversation.banner).toBeNull();
  });

  it("still aborts when the interrupt call fails", async () => {
    vi.useFakeTimers();
    const h = harness({
      speed: 1,
      overrides: {
        interrupt: async () => {
          throw new ApiError("NETWORK", "offline");
        },
      },
    });
    const sending = h.store.getState().send(ACCOUNT_MESSAGE);
    await vi.advanceTimersByTimeAsync(1000);
    const stopping = h.store.getState().stop();
    await vi.advanceTimersByTimeAsync(50);
    await stopping;
    await sending;
    expect(lastTurn(h).phase).toBe("interrupted");
    // The mock stored the interrupted turn when the request was aborted: its trace is merged.
    expect(lastTurn(h).trace?.status).toBe("interrupted");
  });

  it("does nothing when no reply is streaming", async () => {
    const h = harness();
    await h.store.getState().stop();
    expect(turns(h)).toEqual([]);
  });

  it("queues a message sent while a stop is settling", async () => {
    vi.useFakeTimers();
    const h = harness({ speed: 1 });
    const sending = h.store.getState().send(ACCOUNT_MESSAGE);
    await vi.advanceTimersByTimeAsync(1000);
    const stopping = h.store.getState().stop();
    const next = h.store.getState().send("What is the weather?");
    await vi.advanceTimersByTimeAsync(2000);
    await Promise.all([sending, stopping, next]);
    expect(turns(h).map((item) => item.phase)).toEqual(["interrupted", "declined"]);
  });
});

describe("new conversation", () => {
  it("clears the session and ignores what the old stream still delivers", async () => {
    vi.useFakeTimers();
    const h = harness({ speed: 1 });
    const sending = h.store.getState().send(ACCOUNT_MESSAGE);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.storage.get(STORAGE_KEYS.sessionId)).not.toBeNull();

    h.store.getState().newConversation();
    expect(turns(h)).toEqual([]);
    expect(h.store.getState().conversation.sessionId).toBeNull();
    expect(h.storage.get(STORAGE_KEYS.sessionId)).toBeNull();

    await vi.advanceTimersByTimeAsync(5000);
    await sending;
    expect(turns(h)).toEqual([]);
    expect(h.store.getState().conversation.connection).toBe("idle");

    const next = h.store.getState().send("What is the weather?");
    await vi.advanceTimersByTimeAsync(1000);
    await next;
    expect(h.requests.at(-1)?.session_id).toBeNull();
    expect(turns(h)).toHaveLength(1);
  });
});

describe("chaos flags", () => {
  it("opens a session when needed, saves the flags, and they reset after one turn", async () => {
    const h = harness();
    await h.store.getState().updateChaos({ llm_all_down: true });
    const sessionId = h.store.getState().conversation.sessionId;
    expect(sessionId).not.toBeNull();
    expect(h.storage.get(STORAGE_KEYS.sessionId)).toBe(sessionId);
    expect(h.store.getState()).toMatchObject({ chaosSaving: false, chaosError: null });
    expect(h.store.getState().chaos.llm_all_down).toBe(true);

    await h.store.getState().send("Can I get a refund?");
    expect(h.requests[0]?.session_id).toBe(sessionId);
    expect(lastTurn(h).notices.map((notice) => notice.source)).toEqual(["fallback", "fallback"]);
    expect(h.store.getState().conversation.degraded).not.toBeNull();
    expect(h.store.getState().chaos).toEqual(DEFAULT_CHAOS);

    await h.store.getState().send("Can I get a refund?");
    expect(lastTurn(h).notices).toEqual([]);
    expect(h.store.getState().conversation.degraded).toBeNull();
  });

  it("keeps sticky flags after a turn", async () => {
    const h = harness();
    await h.store.getState().updateChaos({ llm_timeout: true, sticky: true });
    await h.store.getState().send("Can I get a refund?");
    expect(h.store.getState().chaos).toMatchObject({ llm_timeout: true, sticky: true });
  });

  it("shows the change at once and rolls back when saving fails", async () => {
    let failing = false;
    const h = harness();
    const working = h.api.setChaos;
    h.api.setChaos = async (sessionId, flags) => {
      if (failing) {
        throw new ApiError("CHAOS_DISABLED", "Chaos is disabled on this server.", 403);
      }
      return working(sessionId, flags);
    };
    await h.store.getState().updateChaos({ tool_slow_ms: 800 });
    failing = true;
    const saving = h.store.getState().updateChaos({ retrieval_down: true });
    expect(h.store.getState()).toMatchObject({ chaosSaving: true, chaos: { retrieval_down: true } });
    await saving;
    expect(h.store.getState()).toMatchObject({
      chaosSaving: false,
      chaosError: "Chaos is disabled on this server.",
      chaos: { retrieval_down: false, tool_slow_ms: 800 },
    });
  });

  it("applies only the latest of several quick changes", async () => {
    const resolvers: Array<() => void> = [];
    const h = harness();
    const working = h.api.setChaos;
    h.api.setChaos = (sessionId, flags) =>
      new Promise((resolve) => {
        resolvers.push(() => resolve(working(sessionId, flags)));
      });
    await h.api.createSession().then((snapshot) => {
      h.storage.set(STORAGE_KEYS.sessionId, snapshot.session_id);
    });
    await h.store.getState().init();

    const first = h.store.getState().updateChaos({ llm_timeout: true });
    const second = h.store.getState().updateChaos({ llm_rate_limit: true });
    await vi.waitFor(() => expect(resolvers).toHaveLength(2));
    // Answer out of order: the stale response must not overwrite the newer intent.
    resolvers[1]?.();
    await second;
    resolvers[0]?.();
    await first;
    expect(h.store.getState().chaos).toMatchObject({ llm_timeout: true, llm_rate_limit: true });
    expect(h.store.getState().chaosSaving).toBe(false);
  });
});

describe("drawer", () => {
  it("persists the open state and follows the latest turn after a new message", async () => {
    const h = harness();
    h.store.getState().setDrawerOpen(true);
    expect(h.storage.get(STORAGE_KEYS.drawerOpen)).toBe("1");
    h.store.getState().setDrawerTab("retrieval");
    await h.store.getState().send("What is the weather?");
    const turnId = lastTurn(h).id;

    h.store.getState().setDrawerOpen(false);
    h.store.getState().inspectTurn(turnId);
    expect(h.store.getState().drawer).toEqual({ open: true, tab: "retrieval", turnId });
    expect(h.storage.get(STORAGE_KEYS.drawerOpen)).toBe("1");

    await h.store.getState().send("Can I get a refund?");
    expect(h.store.getState().drawer.turnId).toBeNull();
    h.store.getState().selectTurn(turnId);
    expect(h.store.getState().drawer.turnId).toBe(turnId);
  });
});

describe("events after the fact", () => {
  it("does not let a superseded run write into the new conversation", async () => {
    let deliver: ((event: AgentEvent) => void) | undefined;
    let finish: (() => void) | undefined;
    const h = harness({
      overrides: {
        streamChat: (_request: ChatStreamRequest, handlers: StreamHandlers) =>
          new Promise<void>((resolve) => {
            deliver = handlers.onEvent;
            finish = resolve;
          }),
      },
    });
    const sending = h.store.getState().send("hello");
    h.store.getState().newConversation();
    deliver?.({ seq: 1, ts: 1, turn_id: null, type: "session", session_id: "s_old", channel: "chat", customer: null, resumed: false });
    finish?.();
    await sending;
    expect(h.store.getState().conversation.sessionId).toBeNull();
    expect(h.storage.get(STORAGE_KEYS.sessionId)).toBeNull();
  });
});

describe("voice support", () => {
  it("tells listeners about every event of a turn", async () => {
    const h = harness();
    const types: string[] = [];
    const unsubscribe = h.store.getState().subscribeEvents((event) => types.push(event.type));
    await h.store.getState().send("What is the weather?", { channel: "voice" });
    expect(types[0]).toBe("session");
    expect(types).toContain("message.delta");
    expect(types.at(-1)).toBe("turn.completed");
    expect(h.requests[0]?.channel).toBe("voice");
    expect(lastTurn(h).channel).toBe("voice");

    unsubscribe();
    const count = types.length;
    await h.store.getState().send("Can I get a refund after three weeks?");
    expect(types).toHaveLength(count);
  });

  it("reports the heard text instead of the received text when stopping", async () => {
    const interrupt = vi.fn(async () => ({ interrupted: true }));
    const h = harness({ speed: 1, overrides: { interrupt } });
    const turn = h.store.getState().send("What is your refund policy?", { channel: "voice" });
    await vi.waitFor(() => expect(lastTurn(h).assistant?.text).toBeTruthy(), { timeout: 5000 });
    await h.store.getState().interruptSpeech("Refunds are");
    await turn;
    expect(interrupt).toHaveBeenCalledWith(h.store.getState().conversation.sessionId, {
      turn_id: lastTurn(h).id,
      heard_text: "Refunds are",
    });
  });

  it("reports what was heard of a reply that already finished", async () => {
    const interrupt = vi.fn(async () => ({ interrupted: true }));
    const h = harness({ overrides: { interrupt } });
    await h.store.getState().send("What is your refund policy?", { channel: "voice" });
    await h.store.getState().interruptSpeech("Refunds are");
    expect(interrupt).toHaveBeenCalledWith(h.store.getState().conversation.sessionId, {
      turn_id: lastTurn(h).id,
      heard_text: "Refunds are",
    });
  });

  it("shows a finished reply as interrupted once the server cut it to what was heard", async () => {
    const h = harness();
    await h.store.getState().send("What is your refund policy?", { channel: "voice" });
    const full = lastTurn(h).assistant?.text ?? "";
    expect(lastTurn(h).assistant?.interrupted).toBe(false);
    const snapshot = await h.api.getSession(h.store.getState().conversation.sessionId ?? "");
    const stored = snapshot?.transcript.at(-1);
    const cut = stored ? { ...stored, text: "Refunds", interrupted: true } : null;
    const getSession = vi.fn(async () =>
      snapshot && cut ? { ...snapshot, transcript: [...snapshot.transcript.slice(0, -1), cut] } : null,
    );
    Object.assign(h.api, { interrupt: vi.fn(async () => ({ interrupted: true })), getSession });

    await h.store.getState().interruptSpeech("Refunds");

    expect(full.length).toBeGreaterThan("Refunds".length);
    expect(lastTurn(h).assistant).toMatchObject({ text: "Refunds", interrupted: true });
  });

  it("leaves a finished reply alone when the server did not cut it", async () => {
    const h = harness();
    await h.store.getState().send("What is your refund policy?", { channel: "voice" });
    const before = lastTurn(h).assistant;
    Object.assign(h.api, { interrupt: vi.fn(async () => ({ interrupted: false })) });

    await h.store.getState().interruptSpeech("Refunds");

    expect(lastTurn(h).assistant).toEqual(before);
  });

  it("does nothing without a session", async () => {
    const interrupt = vi.fn();
    const h = harness({ overrides: { interrupt } });
    await h.store.getState().interruptSpeech("anything");
    expect(interrupt).not.toHaveBeenCalled();
  });
});
