/**
 * Transport: REST helpers and the POST server-sent-events client.
 *
 * Everything goes through an injected `fetch`. In mock mode that is the in-browser mock
 * backend (src/mock), so the request building, error mapping, and stream parsing below are
 * the same code in mock mode, in tests, and against the real server.
 */

import type {
  AgentEvent,
  ChaosFlags,
  ChatStreamRequest,
  ConfigResponse,
  InterruptRequest,
  InterruptResponse,
  SessionSnapshot,
  Trace,
} from "@/contract/protocol";
import { isRecord, parseAgentEvent } from "@/contract/protocol";

import { API_BASE_URL, IS_MOCK } from "./env";
import { readEventStream } from "./sse";

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

/** The server sends a heartbeat every 15 seconds. Three missed beats means the stream is dead. */
export const DEFAULT_IDLE_TIMEOUT_MS = 45_000;

export type ApiErrorCode =
  | "INVALID_REQUEST"
  | "SESSION_NOT_FOUND"
  | "CHAOS_DISABLED"
  | "INTERNAL"
  | "NETWORK"
  | "STREAM_STALLED"
  | "BAD_RESPONSE"
  | (string & {});

export class ApiError extends Error {
  readonly code: ApiErrorCode;
  /** HTTP status, or 0 when no response was received. */
  readonly status: number;

  constructor(code: ApiErrorCode, message: string, status = 0, options?: ErrorOptions) {
    super(message, options);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
  }

  /** Whether sending the same request again can reasonably succeed. */
  get retryable(): boolean {
    return (
      this.code === "NETWORK" ||
      this.code === "STREAM_STALLED" ||
      this.code === "BAD_RESPONSE" ||
      this.status >= 500
    );
  }
}

/**
 * True for the rejection of an aborted fetch. Checked by name, not with instanceof: a
 * DOMException from another realm (an iframe, a test environment) is not an Error here.
 */
export function isAbortError(error: unknown): boolean {
  return isRecord(error) && error.name === "AbortError";
}

export interface StreamHandlers {
  onEvent: (event: AgentEvent) => void;
  /** A frame that could not be used: an unknown event type or malformed data. */
  onSkipped?: (reason: string) => void;
  signal?: AbortSignal;
  idleTimeoutMs?: number;
}

export interface ApiClient {
  getConfig(signal?: AbortSignal): Promise<ConfigResponse>;
  createSession(): Promise<SessionSnapshot>;
  /** Resolves to null when the session is unknown or expired. */
  getSession(sessionId: string, signal?: AbortSignal): Promise<SessionSnapshot | null>;
  getTraces(sessionId: string, signal?: AbortSignal): Promise<Trace[]>;
  setChaos(sessionId: string, flags: ChaosFlags): Promise<ChaosFlags>;
  interrupt(sessionId: string, body: InterruptRequest): Promise<InterruptResponse>;
  /**
   * Run one chat turn. Resolves when the server closes the stream, rejects with ApiError on
   * transport failures and with the fetch AbortError when `signal` is aborted.
   */
  streamChat(request: ChatStreamRequest, handlers: StreamHandlers): Promise<void>;
}

async function errorFromResponse(response: Response): Promise<ApiError> {
  let code: ApiErrorCode = response.status >= 500 ? "INTERNAL" : "BAD_RESPONSE";
  let message = `The server answered ${response.status}.`;
  try {
    const body: unknown = await response.json();
    if (isRecord(body) && isRecord(body.error)) {
      if (typeof body.error.code === "string") {
        code = body.error.code;
      }
      if (typeof body.error.message === "string") {
        message = body.error.message;
      }
    }
  } catch {
    // Not the JSON error envelope (a proxy error page, for example). Keep the defaults.
  }
  return new ApiError(code, message, response.status);
}

export function createApiClient(options: { baseUrl: string; fetch: FetchLike }): ApiClient {
  const { baseUrl } = options;

  async function send(path: string, init?: RequestInit): Promise<Response> {
    try {
      return await options.fetch(`${baseUrl}${path}`, init);
    } catch (error) {
      if (isAbortError(error)) {
        throw error;
      }
      throw new ApiError("NETWORK", "Could not reach the support service.", 0, { cause: error });
    }
  }

  async function json<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await send(path, {
      ...init,
      headers: { Accept: "application/json", ...init?.headers },
    });
    if (!response.ok) {
      throw await errorFromResponse(response);
    }
    try {
      return (await response.json()) as T;
    } catch (error) {
      throw new ApiError("BAD_RESPONSE", "The server sent an unreadable response.", response.status, {
        cause: error,
      });
    }
  }

  function jsonBody(method: string, body: unknown): RequestInit {
    return {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    };
  }

  const session = (sessionId: string) => `/api/sessions/${encodeURIComponent(sessionId)}`;

  return {
    getConfig: (signal) => json<ConfigResponse>("/api/config", { signal }),

    createSession: () => json<SessionSnapshot>("/api/sessions", { method: "POST" }),

    async getSession(sessionId, signal) {
      try {
        return await json<SessionSnapshot>(session(sessionId), { signal });
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          return null;
        }
        throw error;
      }
    },

    getTraces: (sessionId, signal) => json<Trace[]>(`${session(sessionId)}/traces`, { signal }),

    setChaos: (sessionId, flags) =>
      json<ChaosFlags>(`${session(sessionId)}/chaos`, jsonBody("PUT", flags)),

    interrupt: (sessionId, body) =>
      json<InterruptResponse>(`${session(sessionId)}/interrupt`, {
        ...jsonBody("POST", body),
        // Lets the request finish when the page is being closed mid-turn.
        keepalive: true,
      }),

    async streamChat(request, handlers) {
      const idleTimeoutMs = handlers.idleTimeoutMs ?? DEFAULT_IDLE_TIMEOUT_MS;
      // The caller's signal and the idle watchdog both abort this one controller.
      const controller = new AbortController();
      const forwardAbort = () => controller.abort(handlers.signal?.reason);
      if (handlers.signal?.aborted) {
        forwardAbort();
      }
      handlers.signal?.addEventListener("abort", forwardAbort, { once: true });

      let stalled = false;
      let watchdog: ReturnType<typeof setTimeout> | undefined;
      const armWatchdog = () => {
        clearTimeout(watchdog);
        watchdog = setTimeout(() => {
          stalled = true;
          controller.abort();
        }, idleTimeoutMs);
      };

      try {
        armWatchdog();
        const init = jsonBody("POST", request);
        const response = await send("/api/chat/stream", {
          ...init,
          headers: { ...init.headers, Accept: "text/event-stream" },
          signal: controller.signal,
        });
        if (!response.ok) {
          throw await errorFromResponse(response);
        }
        if (!response.body) {
          throw new ApiError("BAD_RESPONSE", "The server sent an empty stream.", response.status);
        }
        await readEventStream(
          response.body,
          (message) => {
            let payload: unknown;
            try {
              payload = JSON.parse(message.data);
            } catch {
              handlers.onSkipped?.(`malformed JSON in "${message.event}" frame`);
              return;
            }
            const parsed = parseAgentEvent(payload);
            if (parsed.kind === "event") {
              handlers.onEvent(parsed.event);
            } else if (parsed.kind === "unknown") {
              handlers.onSkipped?.(`unknown event type "${parsed.type}"`);
            } else {
              handlers.onSkipped?.(parsed.reason);
            }
          },
          { onActivity: armWatchdog },
        );
      } catch (error) {
        if (stalled) {
          throw new ApiError("STREAM_STALLED", "The connection went quiet for too long.", 0, {
            cause: error,
          });
        }
        if (error instanceof ApiError || isAbortError(error)) {
          throw error;
        }
        throw new ApiError("NETWORK", "The connection was lost.", 0, { cause: error });
      } finally {
        clearTimeout(watchdog);
        handlers.signal?.removeEventListener("abort", forwardAbort);
      }
    },
  };
}

/**
 * The mock backend is imported on demand so that none of it, fixtures included, is ever
 * downloaded by a browser unless the app was built with NEXT_PUBLIC_MOCK=1.
 */
const lazyMockFetch: FetchLike = async (input, init) => {
  const { mockFetch } = await import("@/mock/backend");
  return mockFetch(input, init);
};

let defaultClient: ApiClient | undefined;

/** The client the app uses: the real network, or the mock backend in mock mode. */
export function getApiClient(): ApiClient {
  defaultClient ??= createApiClient({
    baseUrl: API_BASE_URL,
    fetch: IS_MOCK ? lazyMockFetch : (input, init) => fetch(input, init),
  });
  return defaultClient;
}
