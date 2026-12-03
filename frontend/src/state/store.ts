/**
 * The application store: the reduced conversation plus the things around it (capabilities,
 * chaos flags, drawer state) and the actions that talk to the transport.
 *
 * The store is created through a factory with its dependencies injected, so tests drive it
 * with a fake transport and the voice channel can reuse `send` with another channel later.
 */

import { createStore, type StoreApi } from "zustand/vanilla";

import type {
  ActionDecision,
  AgentEvent,
  ChaosFlags,
  Channel,
  ConfigResponse,
  DisplayMessage,
  PendingAction,
} from "@/contract/protocol";
import { ApiError, isAbortError, type ApiClient } from "@/lib/api";
import { STORAGE_KEYS, type KeyValueStore } from "@/lib/storage";

import { createInitialState, reduce } from "./reducer";
import { isLive } from "./turn";
import type { ConversationAction, ConversationState, TurnError } from "./types";

export const DRAWER_TABS = ["timeline", "llm", "retrieval", "tools", "prompt", "guardrails"] as const;
export type DrawerTab = (typeof DRAWER_TABS)[number];

export const MAX_MESSAGE_LENGTH = 4000;

export const DEFAULT_CHAOS: ChaosFlags = {
  llm_timeout: false,
  llm_rate_limit: false,
  llm_server_error: false,
  llm_all_down: false,
  tool_failure: "off",
  tool_failure_target: null,
  tool_slow_ms: 0,
  retrieval_down: false,
  sticky: false,
};

/** Same rule as ChaosFlags.any_active() in the Python contract. */
export function chaosActive(flags: ChaosFlags): boolean {
  return (
    flags.llm_timeout ||
    flags.llm_rate_limit ||
    flags.llm_server_error ||
    flags.llm_all_down ||
    flags.tool_failure !== "off" ||
    flags.tool_slow_ms > 0 ||
    flags.retrieval_down
  );
}

export const DECISION_MESSAGES: Record<ActionDecision["decision"], string> = {
  confirm: "Yes, go ahead.",
  cancel: "No, cancel that.",
};

export interface DrawerState {
  open: boolean;
  tab: DrawerTab;
  /** The inspected turn, or null to follow the latest one. */
  turnId: string | null;
}

export interface ChatState {
  conversation: ConversationState;
  /** idle until `init` runs, ready once config and any stored session are loaded. */
  boot: "idle" | "loading" | "ready";
  config: ConfigResponse | null;
  configError: string | null;
  chaos: ChaosFlags;
  chaosSaving: boolean;
  chaosError: string | null;
  drawer: DrawerState;
}

export interface SendOptions {
  actionDecision?: ActionDecision;
  channel?: Channel;
  /** A failed turn this message retries. */
  retryOf?: string;
}

export interface StopOptions {
  heardText?: string | null;
}

export interface ChatActions {
  init(): Promise<void>;
  loadConfig(): Promise<void>;
  /** Send a message. Resolves when the turn has ended, however it ended. */
  send(text: string, options?: SendOptions): Promise<void>;
  /**
   * Stop the reply that is streaming. `heardText` overrides what the server is told the
   * customer heard (voice passes the text actually spoken, not the text received).
   */
  stop(options?: StopOptions): Promise<void>;
  /**
   * Interrupt a spoken reply. Stops the stream when it is still running, otherwise reports
   * what was heard of the last finished turn. Resolves when the server has been told.
   */
  interruptSpeech(heardText: string): Promise<void>;
  /** Listen to every event of every stream, as the transport delivers it. Returns an unsubscribe. */
  subscribeEvents(listener: (event: AgentEvent) => void): () => void;
  retry(turnId: string): Promise<void>;
  decide(action: PendingAction, decision: ActionDecision["decision"]): Promise<void>;
  newConversation(): void;
  dismissBanner(): void;
  updateChaos(patch: Partial<ChaosFlags>): Promise<void>;
  setDrawerOpen(open: boolean): void;
  setDrawerTab(tab: DrawerTab): void;
  selectTurn(turnId: string | null): void;
  /** Open the drawer on one turn. */
  inspectTurn(turnId: string): void;
}

export type ChatStore = ChatState & ChatActions;
export type ChatStoreApi = StoreApi<ChatStore>;

export interface ChatDeps {
  api: ApiClient;
  storage: KeyValueStore;
  newId?: () => string;
  /** How long a stopped stream may take to finish gracefully before it is aborted. */
  stopGraceMs?: number;
  /** Frames the transport skipped (unknown event types, malformed data). */
  onSkipped?: (reason: string) => void;
  /**
   * Decides whether the drawer starts open, given the stored preference (null when the
   * customer never chose). The browser implementation looks at the viewport width.
   */
  drawerStartsOpen?: (preference: boolean | null) => boolean;
}

interface ActiveRun {
  controller: AbortController;
  finished: Promise<void>;
  /** The customer pressed stop: whatever ends the stream now is not an error. */
  stopped: boolean;
}

function toTurnError(error: unknown): TurnError {
  if (error instanceof ApiError) {
    return { code: error.code, message: error.message, retryable: error.retryable };
  }
  return {
    code: "CLIENT_ERROR",
    message: "Something went wrong while handling the reply.",
    retryable: true,
  };
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function defaultId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
}

export function selectIsBusy(state: ChatState): boolean {
  return state.conversation.activeTurnId !== null;
}

export function createChatStore(deps: ChatDeps): ChatStoreApi {
  const newId = deps.newId ?? defaultId;
  const stopGraceMs = deps.stopGraceMs ?? 1500;
  let active: ActiveRun | null = null;
  let stopping: Promise<void> | null = null;
  let chaosRequest = 0;
  const listeners = new Set<(event: AgentEvent) => void>();
  /** The flags the server last confirmed, restored if a save fails. */
  let confirmedChaos = DEFAULT_CHAOS;

  return createStore<ChatStore>()((set, get) => {
    const dispatch = (action: ConversationAction) => {
      set((state) => {
        const conversation = reduce(state.conversation, action);
        return conversation === state.conversation ? state : { conversation };
      });
    };

    const onEvent = (event: AgentEvent) => {
      if (event.type === "session") {
        deps.storage.set(STORAGE_KEYS.sessionId, event.session_id);
      }
      dispatch({ type: "event", event });
      for (const listener of [...listeners]) {
        listener(event);
      }
      // The server clears one-shot chaos flags after a turn. Mirror that locally.
      if (event.type === "turn.completed" && !get().chaos.sticky && chaosActive(get().chaos)) {
        confirmedChaos = DEFAULT_CHAOS;
        set({ chaos: DEFAULT_CHAOS });
      }
    };

    const runTurn = async (text: string, options: SendOptions): Promise<void> => {
      const localId = `local:${newId()}`;
      dispatch({
        type: "request.started",
        localId,
        text,
        channel: options.channel ?? "chat",
        actionDecision: options.actionDecision ?? null,
        retryOf: options.retryOf ?? null,
      });
      set((state) => ({ drawer: { ...state.drawer, turnId: null } }));

      const controller = new AbortController();
      let release: () => void = () => undefined;
      const run: ActiveRun = {
        controller,
        finished: new Promise<void>((resolve) => {
          release = resolve;
        }),
        stopped: false,
      };
      active = run;
      // A run that was replaced (new conversation) must not touch the state that replaced it.
      const current = () => active === run;
      try {
        await deps.api.streamChat(
          {
            session_id: get().conversation.sessionId,
            message: text,
            channel: options.channel ?? "chat",
            client_message_id: localId,
            action_decision: options.actionDecision ?? null,
          },
          {
            onEvent: (event) => {
              if (current()) {
                onEvent(event);
              }
            },
            onSkipped: deps.onSkipped,
            signal: controller.signal,
          },
        );
        if (current()) {
          dispatch({ type: "request.finished" });
        }
      } catch (error) {
        if (current()) {
          // A request that was stopped or aborted (barge-in, stop button, a newer turn) is
          // never shown as a failure, whatever error the aborted fetch surfaced with.
          dispatch(
            run.stopped || controller.signal.aborted || isAbortError(error)
              ? { type: "request.aborted" }
              : { type: "request.failed", error: toTurnError(error) },
          );
        }
      } finally {
        if (current()) {
          active = null;
        }
        release();
      }
    };

    const applyChaos = async (flags: ChaosFlags): Promise<void> => {
      const request = (chaosRequest += 1);
      set({ chaos: flags, chaosSaving: true, chaosError: null });
      try {
        let sessionId = get().conversation.sessionId;
        if (sessionId === null) {
          // Chaos flags live on a session, so one is opened before the first message.
          const snapshot = await deps.api.createSession();
          sessionId = snapshot.session_id;
          deps.storage.set(STORAGE_KEYS.sessionId, sessionId);
          if (get().conversation.sessionId === null) {
            dispatch({ type: "session.restored", snapshot, traces: [] });
          }
        }
        const stored = await deps.api.setChaos(sessionId, flags);
        if (request === chaosRequest) {
          confirmedChaos = stored;
          set({ chaos: stored, chaosSaving: false });
        }
      } catch (error) {
        if (request === chaosRequest) {
          set({
            chaos: confirmedChaos,
            chaosSaving: false,
            chaosError: errorMessage(error, "Could not update the chaos flags."),
          });
        }
      }
    };

    return {
      conversation: createInitialState(),
      boot: "idle",
      config: null,
      configError: null,
      chaos: DEFAULT_CHAOS,
      chaosSaving: false,
      chaosError: null,
      drawer: { open: false, tab: "timeline", turnId: null },

      async init() {
        if (get().boot !== "idle") {
          return; // effects run twice in development: boot only once
        }
        const stored = deps.storage.get(STORAGE_KEYS.drawerOpen);
        const preference = stored === null ? null : stored === "1";
        const open = deps.drawerStartsOpen?.(preference) ?? preference ?? false;
        set((state) => ({ boot: "loading", drawer: { ...state.drawer, open } }));
        const restore = async () => {
          const sessionId = deps.storage.get(STORAGE_KEYS.sessionId);
          if (sessionId === null) {
            return;
          }
          try {
            const snapshot = await deps.api.getSession(sessionId);
            if (snapshot === null) {
              deps.storage.remove(STORAGE_KEYS.sessionId);
              return;
            }
            // The transcript alone is enough to restore the conversation.
            const traces = await deps.api.getTraces(sessionId).catch(() => []);
            if (get().conversation.turns.length === 0) {
              confirmedChaos = snapshot.chaos;
              dispatch({ type: "session.restored", snapshot, traces });
              set({ chaos: snapshot.chaos });
            }
          } catch {
            // Backend unreachable: keep the id so a later reload can still restore.
          }
        };
        await Promise.all([get().loadConfig(), restore()]);
        set({ boot: "ready" });
      },

      async loadConfig() {
        try {
          const config = await deps.api.getConfig();
          set({ config, configError: null });
        } catch (error) {
          set({ configError: errorMessage(error, "Could not load the service configuration.") });
        }
      },

      async send(text, options = {}) {
        const message = text.trim();
        if (message === "" || message.length > MAX_MESSAGE_LENGTH) {
          return;
        }
        if (stopping) {
          await stopping; // a stop is still settling: queue behind it
        }
        if (active !== null) {
          return;
        }
        await runTurn(message, options);
      },

      async stop(options = {}) {
        const run = active;
        if (run === null || stopping) {
          return;
        }
        const { conversation } = get();
        const turn = conversation.turns.find((item) => item.id === conversation.activeTurnId);
        const sessionId = conversation.sessionId;
        // The interface reflects the stop at once. The network settles afterwards.
        run.stopped = true;
        dispatch({ type: "request.aborted" });

        const settle = async () => {
          try {
            if (sessionId !== null) {
              await deps.api.interrupt(sessionId, {
                turn_id: turn?.acknowledged ? turn.id : null,
                heard_text:
                  options.heardText !== undefined ? options.heardText : (turn?.assistant?.text ?? null),
              });
              // Give the server a moment to close the stream with the final message and trace.
              let timer: ReturnType<typeof setTimeout> | undefined;
              await Promise.race([
                run.finished,
                new Promise<void>((resolve) => {
                  timer = setTimeout(resolve, stopGraceMs);
                }),
              ]);
              clearTimeout(timer);
            }
          } catch {
            // Best effort: aborting the request below stops the turn on the server as well.
          } finally {
            run.controller.abort();
          }
          await run.finished;
          if (sessionId !== null && get().conversation.sessionId === sessionId) {
            try {
              dispatch({ type: "traces.merged", traces: await deps.api.getTraces(sessionId) });
            } catch {
              // The trace of the stopped turn stays unavailable until the next reload.
            }
          }
        };
        stopping = settle().finally(() => {
          stopping = null;
        });
        await stopping;
      },

      async interruptSpeech(heardText) {
        if (active !== null) {
          await get().stop({ heardText });
          return;
        }
        const { conversation } = get();
        const last = conversation.turns.at(-1);
        if (conversation.sessionId === null || !last?.acknowledged) {
          return;
        }
        const sessionId = conversation.sessionId;
        try {
          const response = await deps.api.interrupt(sessionId, { turn_id: last.id, heard_text: heardText });
          if (!response.interrupted) {
            return;
          }
          // The server cut the finished reply to what was heard: show the stored version.
          let message: DisplayMessage | null = null;
          try {
            const snapshot = await deps.api.getSession(sessionId);
            message =
              snapshot?.transcript.findLast((item) => item.role === "assistant" && item.turn_id === last.id) ?? null;
          } catch {
            // The flag alone still tells the customer the reply was cut short.
          }
          if (get().conversation.sessionId === sessionId) {
            dispatch({ type: "assistant.interrupted", turnId: last.id, message });
          }
        } catch {
          // Best effort: the reply was already complete, only its stored length is at stake.
        }
      },

      subscribeEvents(listener) {
        listeners.add(listener);
        return () => {
          listeners.delete(listener);
        };
      },

      async retry(turnId) {
        const turn = get().conversation.turns.find((item) => item.id === turnId);
        if (!turn || isLive(turn)) {
          return;
        }
        await get().send(turn.request.text, {
          actionDecision: turn.request.actionDecision ?? undefined,
          channel: turn.channel,
          retryOf: turn.id,
        });
      },

      async decide(action, decision) {
        await get().send(DECISION_MESSAGES[decision], {
          actionDecision: { action_id: action.action_id, decision },
        });
      },

      newConversation() {
        active?.controller.abort();
        active = null;
        chaosRequest += 1;
        confirmedChaos = DEFAULT_CHAOS;
        deps.storage.remove(STORAGE_KEYS.sessionId);
        dispatch({ type: "session.reset" });
        set((state) => ({
          chaos: DEFAULT_CHAOS,
          chaosSaving: false,
          chaosError: null,
          drawer: { ...state.drawer, turnId: null },
        }));
      },

      dismissBanner() {
        dispatch({ type: "banner.dismissed" });
      },

      async updateChaos(patch) {
        await applyChaos({ ...get().chaos, ...patch });
      },

      setDrawerOpen(open) {
        deps.storage.set(STORAGE_KEYS.drawerOpen, open ? "1" : "0");
        set((state) => ({ drawer: { ...state.drawer, open } }));
      },

      setDrawerTab(tab) {
        set((state) => ({ drawer: { ...state.drawer, tab } }));
      },

      selectTurn(turnId) {
        set((state) => ({ drawer: { ...state.drawer, turnId } }));
      },

      inspectTurn(turnId) {
        deps.storage.set(STORAGE_KEYS.drawerOpen, "1");
        set((state) => ({ drawer: { ...state.drawer, open: true, turnId } }));
      },
    };
  });
}
