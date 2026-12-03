/**
 * In-browser stand-in for the FastAPI backend, used when NEXT_PUBLIC_MOCK=1.
 *
 * It implements the REST endpoints and the chat stream of docs/CONTRACT.md behind a
 * `fetch`-shaped function, so the app's real transport code (request building, error
 * mapping, SSE parsing, aborting) runs unchanged against it. Streams are the canonical
 * contract fixtures replayed with their recorded pacing, plus a few scripted flows.
 */

import { FIXTURES } from "@/contract/fixtures.generated";
import type {
  AgentEvent,
  ChaosFlags,
  ChatStreamRequest,
  DisplayMessage,
  InterruptRequest,
  SessionSnapshot,
  Trace,
} from "@/contract/protocol";
import { isRecord } from "@/contract/protocol";
import { MOCK_SPEED } from "@/lib/env";
import { EMPTY_SESSION_TOTALS } from "@/state/turn";

import { applyToolChaos } from "./chaos";
import { MOCK_CONFIG, NO_CHAOS } from "./config";
import { pickScenario, type ScenarioName } from "./scenarios";
import { scriptFromFixture, type TimedEvent, type TurnContext } from "./script";
import {
  cancelActionScript,
  confirmActionScript,
  expiredActionScript,
  handoffScript,
  toolFailureScript,
} from "./synth";

const STORAGE_KEY = "nimbus.mock.sessions.v1";
const MAX_STORED_SESSIONS = 5;
const MAX_MESSAGE_LENGTH = 4000;

interface MockSession {
  snapshot: SessionSnapshot;
  traces: Trace[];
}

/** A turn that is being streamed right now. */
interface ActiveRun {
  turnId: string;
  startedAt: number;
  started: boolean;
  text: string;
  completed: boolean;
  plannedTrace: Trace | null;
  emittedCalls: Set<string>;
  /** Set by the interrupt endpoint. The stream then ends gracefully. */
  interrupt: { heardText: string | null } | null;
  wake: () => void;
}

export interface MockBackendOptions {
  /** Playback speed multiplier. Infinity emits without waiting, for tests. */
  speed?: number;
  /** Where sessions are kept across reloads. Null keeps them in memory only. */
  storage?: Pick<Storage, "getItem" | "setItem"> | null;
  now?: () => number;
}

function abortError(): DOMException {
  return new DOMException("The operation was aborted.", "AbortError");
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function errorResponse(status: number, code: string, message: string): Response {
  return jsonResponse({ error: { code, message } }, status);
}

function randomId(): string {
  return Math.random().toString(36).slice(2, 10);
}

function findTrace(script: readonly TimedEvent[]): Trace | null {
  for (const { event } of script) {
    if (event.type === "trace") {
      return event.trace;
    }
  }
  return null;
}

export class MockBackend {
  private readonly speed: number;
  private readonly storage: Pick<Storage, "getItem" | "setItem"> | null;
  private readonly now: () => number;
  private readonly sessions = new Map<string, MockSession>();
  private readonly runs = new Map<string, ActiveRun>();
  private loaded = false;

  constructor(options: MockBackendOptions = {}) {
    this.speed = options.speed ?? 1;
    this.storage = options.storage ?? null;
    this.now = options.now ?? Date.now;
  }

  /** Bound so it can be passed around as a plain `fetch` replacement. */
  readonly fetch = async (input: string, init: RequestInit = {}): Promise<Response> => {
    if (init.signal?.aborted) {
      throw abortError();
    }
    this.load();
    const url = new URL(input, "http://mock.invalid");
    const method = (init.method ?? "GET").toUpperCase();
    const path = url.pathname.replace(/\/+$/, "");
    const body = this.parseBody(init.body);

    if (method === "GET" && path === "/api/health") {
      return jsonResponse({ status: "ok", version: MOCK_CONFIG.version, checks: {} });
    }
    if (method === "GET" && path === "/api/config") {
      return jsonResponse(MOCK_CONFIG);
    }
    if (method === "POST" && path === "/api/sessions") {
      return jsonResponse(this.createSession().snapshot);
    }
    if (method === "POST" && path === "/api/chat/stream") {
      return this.chatStream(body, init.signal ?? null);
    }
    const trace = /^\/api\/traces\/([^/]+)$/.exec(path);
    if (method === "GET" && trace?.[1]) {
      return this.getTrace(decodeURIComponent(trace[1]));
    }
    const match = /^\/api\/sessions\/([^/]+)(\/[a-z]+)?$/.exec(path);
    if (match?.[1]) {
      return this.sessionRoute(method, decodeURIComponent(match[1]), match[2] ?? "", body);
    }
    return errorResponse(404, "NOT_FOUND", `No mock route for ${method} ${path}`);
  };

  // --------------------------------------------------------------------------- routes

  private sessionRoute(method: string, sessionId: string, sub: string, body: unknown): Response {
    const session = this.sessions.get(sessionId);
    if (!session) {
      return errorResponse(404, "SESSION_NOT_FOUND", "This session is unknown or has expired.");
    }
    if (method === "GET" && sub === "") {
      return jsonResponse(session.snapshot);
    }
    if (method === "DELETE" && sub === "") {
      this.sessions.delete(sessionId);
      this.persist();
      return new Response(null, { status: 204 });
    }
    if (method === "GET" && sub === "/traces") {
      return jsonResponse(session.traces);
    }
    if (method === "PUT" && sub === "/chaos") {
      if (!isRecord(body)) {
        return errorResponse(422, "INVALID_REQUEST", "Chaos flags must be a JSON object.");
      }
      session.snapshot.chaos = { ...NO_CHAOS, ...(body as Partial<ChaosFlags>) };
      this.touch(session);
      return jsonResponse(session.snapshot.chaos);
    }
    if (method === "POST" && sub === "/interrupt") {
      const request = (isRecord(body) ? body : {}) as InterruptRequest;
      const run = this.runs.get(sessionId);
      if (!run || (request.turn_id && request.turn_id !== run.turnId)) {
        return jsonResponse({ interrupted: false });
      }
      run.interrupt = { heardText: request.heard_text ?? null };
      run.wake();
      return jsonResponse({ interrupted: true });
    }
    return errorResponse(404, "NOT_FOUND", `No mock route for ${method} on a session`);
  }

  private getTrace(turnId: string): Response {
    for (const session of this.sessions.values()) {
      const trace = session.traces.find((item) => item.turn_id === turnId);
      if (trace) {
        return jsonResponse(trace);
      }
    }
    return errorResponse(404, "TRACE_NOT_FOUND", "No trace for this turn.");
  }

  private chatStream(body: unknown, signal: AbortSignal | null): Response {
    const request = (isRecord(body) ? body : {}) as Partial<ChatStreamRequest>;
    const message = typeof request.message === "string" ? request.message : "";
    if (message.length === 0 || message.length > MAX_MESSAGE_LENGTH) {
      return errorResponse(422, "INVALID_REQUEST", "message must be 1 to 4000 characters long.");
    }
    const existing = request.session_id ? this.sessions.get(request.session_id) : undefined;
    const session = existing ?? this.createSession();
    const sessionId = session.snapshot.session_id;
    const sessionEvent: AgentEvent = {
      seq: 0,
      ts: 0,
      turn_id: null,
      type: "session",
      session_id: sessionId,
      channel: request.channel ?? "chat",
      customer: session.snapshot.customer,
      resumed: session.snapshot.turn_count > 0,
    };

    if (this.runs.has(sessionId)) {
      return this.sseResponse(signal, async (emit) => {
        emit(sessionEvent);
        emit({
          seq: 0,
          ts: 0,
          turn_id: null,
          type: "error",
          code: "SESSION_BUSY",
          message: "Another reply is still in progress for this conversation.",
          retryable: true,
        });
      });
    }

    const chaos = request.chaos ?? session.snapshot.chaos;
    const turnIndex = session.snapshot.turn_count + 1;
    const context: TurnContext = {
      sessionId,
      turnId: `turn_${sessionId.replace(/^sess_/, "")}_${turnIndex}`,
      turnIndex,
      userText: message,
      channel: request.channel ?? "chat",
      startedAt: this.now(),
    };
    const scenario = pickScenario(
      { message, action_decision: request.action_decision },
      { pendingAction: session.snapshot.pending_action, chaos },
    );
    const script = applyToolChaos(this.buildScript(scenario, context, session, request), chaos);

    const run: ActiveRun = {
      turnId: context.turnId,
      startedAt: context.startedAt,
      started: false,
      text: "",
      completed: false,
      plannedTrace: findTrace(script),
      emittedCalls: new Set(),
      interrupt: null,
      wake: () => undefined,
    };
    this.runs.set(sessionId, run);

    return this.sseResponse(
      signal,
      async (emit, sleep) => {
        emit(sessionEvent);
        for (const item of script) {
          await sleep(item.delayMs, run);
          if (run.interrupt) {
            break;
          }
          this.record(session, run, item.event);
          emit(item.event);
        }
        if (run.interrupt && run.started && !run.completed) {
          for (const event of this.interruptedTail(session, run, context, run.interrupt.heardText)) {
            this.record(session, run, event);
            emit(event);
          }
        }
      },
      (aborted) => {
        // The client went away mid-turn: store what it had seen, as the real runner does.
        if (aborted && run.started && !run.completed) {
          for (const event of this.interruptedTail(session, run, context, null)) {
            this.record(session, run, event);
          }
        }
        this.runs.delete(sessionId);
        if (!chaos.sticky && run.started) {
          session.snapshot.chaos = NO_CHAOS;
        }
        this.touch(session);
      },
    );
  }

  // --------------------------------------------------------------------------- streaming

  private sseResponse(
    signal: AbortSignal | null,
    produce: (
      emit: (event: AgentEvent) => void,
      sleep: (ms: number, run: ActiveRun) => Promise<void>,
    ) => Promise<void>,
    done: (aborted: boolean) => void = () => undefined,
  ): Response {
    const encoder = new TextEncoder();
    // One signal for both ways a client goes away: aborting the request, cancelling the body.
    const gone = new AbortController();
    const onAbort = () => gone.abort();
    signal?.addEventListener("abort", onAbort, { once: true });
    let seq = 0;

    const stream = new ReadableStream<Uint8Array>({
      start: (controller) => {
        const emit = (event: AgentEvent) => {
          if (gone.signal.aborted) {
            return;
          }
          seq += 1;
          const stamped = { ...event, seq, ts: this.now() };
          const frame = `event: ${stamped.type}\ndata: ${JSON.stringify(stamped)}\n\n`;
          controller.enqueue(encoder.encode(frame));
        };
        const sleep = (ms: number, run: ActiveRun) => this.sleep(ms, gone.signal, run);
        void produce(emit, sleep)
          .then(
            () => {
              done(false);
              controller.close();
            },
            (error: unknown) => {
              done(gone.signal.aborted);
              // A cancelled body is already closed. An aborted request errors like fetch does.
              if (signal?.aborted || !gone.signal.aborted) {
                controller.error(gone.signal.aborted ? abortError() : error);
              }
            },
          )
          .finally(() => signal?.removeEventListener("abort", onAbort));
      },
      cancel: () => gone.abort(),
    });
    return new Response(stream, {
      status: 200,
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
    });
  }

  /** Waits for the pacing delay. Rejects when the client is gone, returns early on interrupt. */
  private sleep(ms: number, gone: AbortSignal, run: ActiveRun): Promise<void> {
    if (gone.aborted) {
      return Promise.reject(abortError());
    }
    const scaled = this.speed === Infinity ? 0 : ms / this.speed;
    if (scaled <= 0) {
      return Promise.resolve(); // no timer: a zero delay must not cost a timer tick
    }
    return new Promise((resolve, reject) => {
      const finish = (settle: () => void) => {
        clearTimeout(timer);
        gone.removeEventListener("abort", onAbort);
        settle();
      };
      const onAbort = () => finish(() => reject(abortError()));
      const timer = setTimeout(() => finish(resolve), scaled);
      gone.addEventListener("abort", onAbort, { once: true });
      run.wake = () => finish(resolve);
    });
  }

  private buildScript(
    scenario: ScenarioName,
    context: TurnContext,
    session: MockSession,
    request: Partial<ChatStreamRequest>,
  ): TimedEvent[] {
    const pending = session.snapshot.pending_action;
    switch (scenario) {
      case "action_confirm":
        return pending
          ? confirmActionScript(context, pending)
          : expiredActionScript(context, request.action_decision?.action_id ?? "unknown");
      case "action_cancel":
        return pending
          ? cancelActionScript(context, pending)
          : expiredActionScript(context, request.action_decision?.action_id ?? "unknown");
      case "action_expired":
        return expiredActionScript(context, request.action_decision?.action_id ?? "unknown");
      case "handoff":
        return handoffScript(context, session.snapshot.customer);
      case "tool_failure":
        return toolFailureScript(context, session.snapshot.chaos.tool_failure_target);
      default:
        return scriptFromFixture(FIXTURES[scenario], context);
    }
  }

  /** message.completed, trace, and turn.completed for a turn that was cut short. */
  private interruptedTail(
    session: MockSession,
    run: ActiveRun,
    context: TurnContext,
    heardText: string | null,
  ): AgentEvent[] {
    const elapsed = this.now() - run.startedAt;
    const text = heardText ?? run.text;
    const nowIso = new Date(this.now()).toISOString();
    const base = { seq: 0, ts: 0, turn_id: run.turnId };
    const planned = run.plannedTrace;
    const llmCalls = (planned?.llm_calls ?? []).filter((call) => run.emittedCalls.has(call.call_id));
    const toolCalls = (planned?.tool_calls ?? []).filter((call) =>
      run.emittedCalls.has(call.call_id),
    );
    const totals = {
      latency_ms: elapsed,
      ttft_ms: planned?.totals.ttft_ms ?? null,
      input_tokens: llmCalls.reduce((sum, call) => sum + call.usage.input_tokens, 0),
      output_tokens: llmCalls.reduce((sum, call) => sum + call.usage.output_tokens, 0),
      cache_read_tokens: llmCalls.reduce((sum, call) => sum + call.usage.cache_read_tokens, 0),
      cache_write_tokens: 0,
      cost_usd: llmCalls.reduce((sum, call) => sum + call.cost_usd, 0),
      llm_calls: llmCalls.length,
      tool_calls: toolCalls.length,
    };
    const trace: Trace = {
      turn_id: run.turnId,
      session_id: session.snapshot.session_id,
      channel: context.channel,
      status: "interrupted",
      started_at: new Date(run.startedAt).toISOString(),
      ended_at: nowIso,
      user_text: context.userText,
      assistant_text: text,
      intent: planned?.intent ?? null,
      spans: (planned?.spans ?? [])
        .filter((span) => span.start_ms <= elapsed)
        .map((span) =>
          span.start_ms + (span.latency_ms ?? 0) > elapsed
            ? { ...span, status: "skipped", latency_ms: elapsed - span.start_ms }
            : span,
        ),
      llm_calls: llmCalls,
      tool_calls: toolCalls,
      retrieval: planned?.retrieval ?? null,
      verification: null,
      guardrails: [],
      fallbacks: [],
      prompt: null,
      totals,
    };
    return [
      {
        ...base,
        type: "message.completed",
        message: {
          id: `msg_${run.turnId}`,
          role: "assistant",
          text,
          channel: context.channel,
          turn_id: run.turnId,
          created_at: nowIso,
          interrupted: true,
          citations: [],
        },
      },
      { ...base, type: "trace", trace },
      { ...base, type: "turn.completed", status: "interrupted", totals },
    ];
  }

  /** Server-side bookkeeping: what the real session store would persist for each event. */
  private record(session: MockSession, run: ActiveRun, event: AgentEvent): void {
    const snapshot = session.snapshot;
    switch (event.type) {
      case "turn.started":
        run.started = true;
        snapshot.turn_count += 1;
        snapshot.transcript.push(event.user_message);
        break;
      case "customer.updated":
        snapshot.customer = event.customer;
        break;
      case "message.delta":
        run.text = event.reset ? event.text : run.text + event.text;
        break;
      case "message.completed":
        run.completed = true;
        snapshot.transcript.push(event.message satisfies DisplayMessage);
        break;
      case "llm.call":
        run.emittedCalls.add(event.record.call_id);
        break;
      case "tool.finished":
        run.emittedCalls.add(event.record.call_id);
        break;
      case "action.proposed":
        snapshot.pending_action = event.action;
        break;
      case "action.result":
        if (snapshot.pending_action?.action_id === event.action_id) {
          snapshot.pending_action = null;
        }
        break;
      case "escalation":
        snapshot.tickets.push(event.ticket);
        break;
      case "trace":
        session.traces.push(event.trace);
        break;
      case "turn.completed": {
        const totals = snapshot.totals;
        snapshot.totals = {
          turns: totals.turns + 1,
          llm_calls: totals.llm_calls + event.totals.llm_calls,
          tool_calls: totals.tool_calls + event.totals.tool_calls,
          input_tokens: totals.input_tokens + event.totals.input_tokens,
          output_tokens: totals.output_tokens + event.totals.output_tokens,
          cache_read_tokens: totals.cache_read_tokens + event.totals.cache_read_tokens,
          cache_write_tokens: totals.cache_write_tokens + event.totals.cache_write_tokens,
          cost_usd: totals.cost_usd + event.totals.cost_usd,
          total_latency_ms: totals.total_latency_ms + event.totals.latency_ms,
        };
        break;
      }
      default:
        break;
    }
  }

  // --------------------------------------------------------------------------- sessions

  private createSession(): MockSession {
    const nowIso = new Date(this.now()).toISOString();
    const session: MockSession = {
      snapshot: {
        session_id: `sess_mock_${randomId()}`,
        created_at: nowIso,
        updated_at: nowIso,
        customer: null,
        transcript: [],
        pending_action: null,
        tickets: [],
        turn_count: 0,
        chaos: NO_CHAOS,
        totals: EMPTY_SESSION_TOTALS,
      },
      traces: [],
    };
    this.sessions.set(session.snapshot.session_id, session);
    this.persist();
    return session;
  }

  private touch(session: MockSession): void {
    session.snapshot.updated_at = new Date(this.now()).toISOString();
    this.persist();
  }

  private parseBody(body: RequestInit["body"]): unknown {
    if (typeof body !== "string") {
      return undefined;
    }
    try {
      return JSON.parse(body) as unknown;
    } catch {
      return undefined;
    }
  }

  private load(): void {
    if (this.loaded) {
      return;
    }
    this.loaded = true;
    try {
      const stored: unknown = JSON.parse(this.storage?.getItem(STORAGE_KEY) ?? "[]");
      if (Array.isArray(stored)) {
        for (const session of stored as MockSession[]) {
          this.sessions.set(session.snapshot.session_id, session);
        }
      }
    } catch {
      // Unreadable or blocked storage: start with no sessions.
    }
  }

  private persist(): void {
    if (!this.storage) {
      return;
    }
    const recent = [...this.sessions.values()]
      .sort((a, b) => b.snapshot.updated_at.localeCompare(a.snapshot.updated_at))
      .slice(0, MAX_STORED_SESSIONS);
    try {
      this.storage.setItem(STORAGE_KEY, JSON.stringify(recent));
    } catch {
      // Storage full or blocked: the session still works until the page is closed.
    }
  }
}

function browserStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

let shared: MockBackend | undefined;

/** `fetch` replacement backed by one mock backend per page. */
export function mockFetch(input: string, init?: RequestInit): Promise<Response> {
  shared ??= new MockBackend({ speed: MOCK_SPEED, storage: browserStorage() });
  return shared.fetch(input, init);
}
