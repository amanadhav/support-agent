import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentEvent } from "@/contract/protocol";

import { ApiError, createApiClient, isAbortError, type FetchLike } from "./api";
import { normalizeBaseUrl, parseMockSpeed } from "./env";

const encoder = new TextEncoder();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function sse(frames: string[]): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) {
        controller.enqueue(encoder.encode(frame));
      }
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function frame(event: Record<string, unknown>): string {
  return `event: ${String(event.type)}\ndata: ${JSON.stringify(event)}\n\n`;
}

/** A body that stays open until the request is aborted, like a silent server. */
function hangingResponse(signal: AbortSignal | null | undefined, first?: string): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      if (first) {
        controller.enqueue(encoder.encode(first));
      }
      signal?.addEventListener("abort", () => {
        controller.error(new DOMException("The operation was aborted.", "AbortError"));
      });
    },
  });
  return new Response(stream, { status: 200 });
}

function clientWith(fetch: FetchLike) {
  return createApiClient({ baseUrl: "http://api.test", fetch });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("configuration", () => {
  it("normalises the base URL", () => {
    expect(normalizeBaseUrl(undefined)).toBe("http://localhost:8000");
    expect(normalizeBaseUrl("  ")).toBe("http://localhost:8000");
    expect(normalizeBaseUrl("https://api.example.com//")).toBe("https://api.example.com");
  });

  it("falls back to normal speed for unusable mock speeds", () => {
    expect(parseMockSpeed("4")).toBe(4);
    expect(parseMockSpeed(undefined)).toBe(1);
    expect(parseMockSpeed("0")).toBe(1);
    expect(parseMockSpeed("-2")).toBe(1);
    expect(parseMockSpeed("fast")).toBe(1);
  });
});

describe("REST helpers", () => {
  it("requests the documented paths with the right methods and bodies", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const client = clientWith(async (url, init) => {
      calls.push({
        url,
        method: init?.method ?? "GET",
        body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
      });
      return json(url.endsWith("/traces") ? [] : {});
    });
    const chaos = {
      llm_timeout: true,
      llm_rate_limit: false,
      llm_server_error: false,
      llm_all_down: false,
      tool_failure: "once" as const,
      tool_failure_target: null,
      tool_slow_ms: 0,
      retrieval_down: false,
      sticky: true,
    };

    await client.getConfig();
    await client.createSession();
    await client.getSession("sess a/1");
    await client.getTraces("s1");
    await client.setChaos("s1", chaos);
    await client.interrupt("s1", { turn_id: "t1", heard_text: "so far" });

    expect(calls).toEqual([
      { url: "http://api.test/api/config", method: "GET", body: undefined },
      { url: "http://api.test/api/sessions", method: "POST", body: undefined },
      { url: "http://api.test/api/sessions/sess%20a%2F1", method: "GET", body: undefined },
      { url: "http://api.test/api/sessions/s1/traces", method: "GET", body: undefined },
      { url: "http://api.test/api/sessions/s1/chaos", method: "PUT", body: chaos },
      {
        url: "http://api.test/api/sessions/s1/interrupt",
        method: "POST",
        body: { turn_id: "t1", heard_text: "so far" },
      },
    ]);
  });

  it("resolves an unknown session to null", async () => {
    const client = clientWith(async () =>
      json({ error: { code: "SESSION_NOT_FOUND", message: "gone" } }, 404),
    );
    await expect(client.getSession("missing")).resolves.toBeNull();
  });

  it("maps the error envelope to ApiError", async () => {
    const client = clientWith(async () =>
      json({ error: { code: "CHAOS_DISABLED", message: "Chaos is disabled." } }, 403),
    );
    const error = await client.getTraces("s1").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      code: "CHAOS_DISABLED",
      message: "Chaos is disabled.",
      status: 403,
      retryable: false,
    });
  });

  it("survives an error response that is not the JSON envelope", async () => {
    const client = clientWith(async () => new Response("<html>Bad gateway</html>", { status: 502 }));
    await expect(client.getConfig()).rejects.toMatchObject({
      code: "INTERNAL",
      status: 502,
      retryable: true,
    });
  });

  it("reports a network failure as a retryable NETWORK error", async () => {
    const client = clientWith(async () => {
      throw new TypeError("Failed to fetch");
    });
    await expect(client.getConfig()).rejects.toMatchObject({
      name: "ApiError",
      code: "NETWORK",
      status: 0,
      retryable: true,
    });
  });

  it("reports an unreadable success body as BAD_RESPONSE", async () => {
    const client = clientWith(async () => new Response("not json", { status: 200 }));
    await expect(client.getConfig()).rejects.toMatchObject({ code: "BAD_RESPONSE" });
  });
});

describe("streamChat", () => {
  const heartbeat = { type: "heartbeat", seq: 1, ts: 1, turn_id: null };

  it("posts the request and delivers known events in order", async () => {
    let seen: { url: string; init?: RequestInit } | undefined;
    const client = clientWith(async (url, init) => {
      seen = { url, init };
      return sse([
        frame({ ...heartbeat, seq: 1 }),
        ": keep-alive\n\n",
        frame({ ...heartbeat, seq: 2 }),
      ]);
    });
    const events: AgentEvent[] = [];
    await client.streamChat(
      { session_id: "s1", message: "hi", action_decision: { action_id: "a1", decision: "confirm" } },
      { onEvent: (event) => events.push(event) },
    );

    expect(seen?.url).toBe("http://api.test/api/chat/stream");
    expect(seen?.init?.method).toBe("POST");
    expect(seen?.init?.headers).toMatchObject({
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    });
    expect(JSON.parse(String(seen?.init?.body))).toEqual({
      session_id: "s1",
      message: "hi",
      action_decision: { action_id: "a1", decision: "confirm" },
    });
    expect(events.map((event) => event.seq)).toEqual([1, 2]);
  });

  it("skips malformed frames and unknown event types without stopping", async () => {
    const client = clientWith(async () =>
      sse([
        "event: step\ndata: {not json\n\n",
        frame({ type: "tool.exploded", seq: 2 }),
        "data: 42\n\n",
        frame({ ...heartbeat, seq: 4 }),
      ]),
    );
    const events: AgentEvent[] = [];
    const skipped: string[] = [];
    await client.streamChat(
      { message: "hi" },
      { onEvent: (event) => events.push(event), onSkipped: (reason) => skipped.push(reason) },
    );
    expect(events.map((event) => event.seq)).toEqual([4]);
    expect(skipped).toEqual([
      'malformed JSON in "step" frame',
      'unknown event type "tool.exploded"',
      "payload is not an object",
    ]);
  });

  it("rejects with ApiError when the server refuses the request", async () => {
    const client = clientWith(async () =>
      json({ error: { code: "INVALID_REQUEST", message: "message is required" } }, 422),
    );
    await expect(client.streamChat({ message: "" }, { onEvent: () => undefined })).rejects.toMatchObject({
      code: "INVALID_REQUEST",
      status: 422,
      retryable: false,
    });
  });

  it("rejects with the abort error when the caller aborts, after delivering earlier events", async () => {
    const controller = new AbortController();
    const client = clientWith(async (_url, init) => hangingResponse(init?.signal, frame(heartbeat)));
    const events: AgentEvent[] = [];
    const pending = client.streamChat(
      { message: "hi" },
      {
        onEvent: (event) => {
          events.push(event);
          controller.abort();
        },
        signal: controller.signal,
      },
    );
    const error = await pending.catch((caught: unknown) => caught);
    expect(isAbortError(error)).toBe(true);
    expect(error).not.toBeInstanceOf(ApiError);
    expect(events).toHaveLength(1);
  });

  it("does not start a request for a signal that is already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetch = vi.fn<FetchLike>(async (_url, init) => {
      if (init?.signal?.aborted) {
        throw new DOMException("The operation was aborted.", "AbortError");
      }
      return sse([]);
    });
    const error = await clientWith(fetch)
      .streamChat({ message: "hi" }, { onEvent: () => undefined, signal: controller.signal })
      .catch((caught: unknown) => caught);
    expect(isAbortError(error)).toBe(true);
  });

  it("gives up with STREAM_STALLED when the stream goes quiet", async () => {
    vi.useFakeTimers();
    const client = clientWith(async (_url, init) => hangingResponse(init?.signal, frame(heartbeat)));
    const events: AgentEvent[] = [];
    const pending = client
      .streamChat({ message: "hi" }, { onEvent: (event) => events.push(event), idleTimeoutMs: 1000 })
      .catch((caught: unknown) => caught);
    await vi.advanceTimersByTimeAsync(999);
    expect(events).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(2);
    await expect(pending).resolves.toMatchObject({
      name: "ApiError",
      code: "STREAM_STALLED",
      retryable: true,
    });
  });

  it("reports a connection that drops mid-stream as a NETWORK error", async () => {
    const client = clientWith(async () => {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode(frame(heartbeat)));
          controller.error(new TypeError("network error"));
        },
      });
      return new Response(stream, { status: 200 });
    });
    await expect(client.streamChat({ message: "hi" }, { onEvent: () => undefined })).rejects.toMatchObject({
      code: "NETWORK",
      message: "The connection was lost.",
    });
  });
});
