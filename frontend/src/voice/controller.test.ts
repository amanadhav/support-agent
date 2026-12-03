import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AgentEvent, ChatStreamRequest, EventOf, InterruptRequest } from "@/contract/protocol";
import type { ApiClient, StreamHandlers } from "@/lib/api";
import { createMemoryStorage } from "@/lib/storage";
import { createChatStore, type ChatStoreApi } from "@/state/store";
import { eventOf } from "@/state/testing";

import { ECHO_GRACE_MS, ENDPOINT_SILENCE_MS, VoiceController, type VoiceTiming } from "./controller";
import type { RecognitionLike, RecognitionResultEvent, VoiceEnvironment } from "./environment";

// ---------------------------------------------------------------- fake browser

class FakeRecognition implements RecognitionLike {
  static instances: FakeRecognition[] = [];
  continuous = false;
  interimResults = false;
  lang = "";
  onstart: (() => void) | null = null;
  onresult: ((event: RecognitionResultEvent) => void) | null = null;
  onerror: ((event: { error: string }) => void) | null = null;
  onend: (() => void) | null = null;
  started = 0;
  aborted = false;

  constructor() {
    FakeRecognition.instances.push(this);
  }
  start(): void {
    this.started += 1;
  }
  stop(): void {
    this.onend?.();
  }
  abort(): void {
    this.aborted = true;
  }

  /** Deliver one result: interim text, or a final transcript. */
  say(text: string, isFinal = false): void {
    this.onresult?.({ resultIndex: 0, results: [{ isFinal, 0: { transcript: text } }] });
  }
  fail(error: string): void {
    this.onerror?.({ error });
  }
}

class FakeUtterance {
  lang = "";
  rate = 1;
  voice: unknown = null;
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onboundary: ((event: { name?: string; charIndex: number }) => void) | null = null;
  constructor(readonly text: string) {}
}

class FakeSynth {
  spoken: FakeUtterance[] = [];
  cancelled = 0;
  speak = (utterance: FakeUtterance): void => {
    this.spoken.push(utterance);
  };
  cancel = (): void => {
    this.cancelled += 1;
  };
  getVoices = (): SpeechSynthesisVoice[] => [];
  /** The synthesiser starts the utterance, reaches a word, and optionally finishes it. */
  play(index: number, options: { reached?: number; finish?: boolean } = {}): void {
    const utterance = this.spoken[index];
    utterance?.onstart?.();
    if (options.reached !== undefined) {
      utterance?.onboundary?.({ name: "word", charIndex: options.reached });
    }
    if (options.finish) {
      utterance?.onend?.();
    }
  }
  get texts(): string[] {
    return this.spoken.map((utterance) => utterance.text);
  }
}

interface Rig {
  controller: VoiceController;
  store: ChatStoreApi;
  synth: FakeSynth;
  tracks: { stop: ReturnType<typeof vi.fn> }[];
  closeContext: ReturnType<typeof vi.fn>;
  requests: ChatStreamRequest[];
  interrupts: { sessionId: string; body: InterruptRequest }[];
  streams: { emit(event: AgentEvent): void; end(): void }[];
  recognition(): FakeRecognition;
}

function rig(
  overrides: Partial<VoiceEnvironment> = {},
  getUserMedia?: () => Promise<MediaStream>,
  timing: VoiceTiming = { endpointMs: 0 },
): Rig {
  FakeRecognition.instances = [];
  const synth = new FakeSynth();
  const tracks = [{ stop: vi.fn() }];
  const closeContext = vi.fn(async () => undefined);
  const requests: ChatStreamRequest[] = [];
  const interrupts: { sessionId: string; body: InterruptRequest }[] = [];
  const streams: Rig["streams"] = [];

  const api = {
    getConfig: vi.fn(async () => {
      throw new Error("not used");
    }),
    getTraces: vi.fn(async () => []),
    interrupt: vi.fn(async (sessionId: string, body: InterruptRequest) => {
      interrupts.push({ sessionId, body });
      return { interrupted: true };
    }),
    streamChat: vi.fn((request: ChatStreamRequest, handlers: StreamHandlers) => {
      requests.push(request);
      return new Promise<void>((resolve, reject) => {
        streams.push({ emit: handlers.onEvent, end: resolve });
        handlers.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      });
    }),
  } as unknown as ApiClient; // only the methods the store calls during a voice turn
  const store = createChatStore({ api, storage: createMemoryStorage(), newId: () => "id", stopGraceMs: 10 });

  const analyser = { fftSize: 0, smoothingTimeConstant: 0, getByteFrequencyData: vi.fn() };
  const env: VoiceEnvironment = {
    Recognition: FakeRecognition,
    synth: synth as unknown as SpeechSynthesis,
    Utterance: FakeUtterance as unknown as typeof SpeechSynthesisUtterance,
    getUserMedia:
      getUserMedia ??
      (async () => ({ getTracks: () => tracks }) as unknown as MediaStream),
    createAudioContext: () =>
      ({
        state: "running",
        createAnalyser: () => analyser,
        createMediaStreamSource: () => ({ connect: vi.fn() }),
        close: closeContext,
      }) as unknown as AudioContext,
    ...overrides,
  };
  const controller = new VoiceController(store, env, timing);
  return {
    controller,
    store,
    synth,
    tracks,
    closeContext,
    requests,
    interrupts,
    streams,
    recognition: () => {
      const instance = FakeRecognition.instances.at(-1);
      if (!instance) {
        throw new Error("recognition not started");
      }
      return instance;
    },
  };
}

// ---------------------------------------------------------------- stream helpers

function started(): EventOf<"turn.started"> {
  const base = eventOf("policy_answer", "turn.started");
  return { ...base, turn_id: "t1", channel: "voice", user_message: { ...base.user_message, channel: "voice" } };
}

function delta(text: string, reset = false, messageId = "m1"): AgentEvent {
  return { seq: 1, ts: 1, turn_id: "t1", type: "message.delta", message_id: messageId, text, reset };
}

const flush = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
/** Long enough for a stopped stream to settle (the test store waits 10 ms for a graceful end). */
const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 50));

async function listening(r: Rig): Promise<void> {
  await r.controller.enable();
  expect(r.controller.getModel().state).toBe("listening");
}

/** Say something, let the turn be accepted, and open the stream. */
async function startTurn(r: Rig, text: string): Promise<void> {
  r.recognition().say(text, true);
  await flush();
  const stream = r.streams.at(-1);
  stream?.emit({ ...eventOf("policy_answer", "session"), session_id: "sess_voice" });
  stream?.emit(started());
}

beforeEach(() => {
  vi.spyOn(Date, "now").mockReturnValue(1_000_000);
});

afterEach(() => {
  vi.useRealTimers();
});

// ---------------------------------------------------------------- tests

describe("listening and sending", () => {
  it("opens the microphone with echo cancellation and noise suppression", async () => {
    const getUserMedia = vi.fn(async () => ({ getTracks: () => [] }) as unknown as MediaStream);
    const r = rig({ getUserMedia });
    await listening(r);
    expect(getUserMedia).toHaveBeenCalledWith({
      audio: expect.objectContaining({ echoCancellation: true, noiseSuppression: true }),
    });
    expect(r.recognition()).toMatchObject({ continuous: true, interimResults: true, started: 1 });
    expect(r.controller.getAnalyser()).not.toBeNull();
  });

  it("shows interim text, then sends the final transcript as a voice turn", async () => {
    const r = rig();
    await listening(r);
    r.recognition().say("where is my", false);
    expect(r.controller.getModel()).toMatchObject({ state: "listening", interim: "where is my" });

    r.recognition().say("where is my refund", true);
    expect(r.controller.getModel()).toMatchObject({ state: "listening", interim: "where is my refund" });
    await flush();
    expect(r.controller.getModel()).toMatchObject({ state: "thinking", final: "where is my refund", interim: "" });
    expect(r.requests).toHaveLength(1);
    expect(r.requests[0]).toMatchObject({ message: "where is my refund", channel: "voice" });
    const turn = r.store.getState().conversation.turns.at(-1);
    expect(turn?.channel).toBe("voice");
  });

  it("restarts recognition when the browser ends it while voice mode is on", async () => {
    vi.useFakeTimers();
    const r = rig();
    await r.controller.enable();
    const first = r.recognition();
    first.onend?.();
    await vi.advanceTimersByTimeAsync(300);
    expect(FakeRecognition.instances).toHaveLength(2);
    expect(r.recognition().started).toBe(1);

    r.controller.disable();
    r.recognition().onend?.();
    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeRecognition.instances).toHaveLength(2);
  });
});

describe("speaking the reply", () => {
  it("speaks sentence by sentence while tokens stream, without markdown or citations", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "refund policy");
    r.streams[0]?.emit(delta("**Refunds** take five days"));
    expect(r.synth.texts).toEqual([]);
    r.streams[0]?.emit(delta(" [1]. You can ask in the"));
    r.streams[0]?.emit(delta(" billing page. Anything else"));
    expect(r.synth.texts).toEqual(["Refunds take five days.", "You can ask in the billing page."]);
    expect(r.controller.getModel().state).toBe("speaking");
  });

  it("speaks the remainder when the message completes and returns to listening when done", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("Happy to help"));
    r.streams[0]?.emit({ ...eventOf("policy_answer", "message.completed"), turn_id: "t1" });
    expect(r.synth.texts).toEqual(["Happy to help"]);

    r.streams[0]?.end();
    await flush();
    expect(r.controller.getModel().state).toBe("speaking"); // still talking
    r.synth.play(0, { finish: true });
    expect(r.controller.getModel().state).toBe("listening");
  });

  it("goes straight back to listening when a turn has nothing to speak", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.end();
    await flush();
    expect(r.controller.getModel().state).toBe("listening");
    expect(r.synth.texts).toEqual([]);
  });

  it("drops queued and spoken text for the message when a delta resets it", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("First draft is here. Second draft is here. Third"));
    expect(r.synth.texts).toHaveLength(2);
    r.synth.play(0, { finish: true });
    const cancelledBefore = r.synth.cancelled;

    r.streams[0]?.emit(delta("A better answer arrives. Then more", true));
    expect(r.synth.cancelled).toBeGreaterThan(cancelledBefore);
    expect(r.synth.texts.at(-1)).toBe("A better answer arrives.");
    // Heard text starts over: only the new text counts for a later interruption.
    r.synth.play(2, { reached: 8 });
    r.controller.stop();
    expect(r.interrupts.at(-1)?.body.heard_text).toBe("A better");
  });
});

describe("barge-in", () => {
  it("cancels speech, aborts the stream, reports heard text, and keeps the new utterance", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "tell me about plans");
    r.streams[0]?.emit(delta("The Pro plan costs twenty dollars. It includes email support. More"));
    r.synth.play(0, { finish: true });
    r.synth.play(1, { reached: 3 }); // reached "includes"

    // The microphone picks up the customer talking over the assistant.
    r.recognition().say("hold on what about", false);
    expect(r.synth.cancelled).toBeGreaterThan(0);
    expect(r.controller.getModel()).toMatchObject({ state: "listening", interim: "hold on what about" });
    await settle();
    expect(r.interrupts).toHaveLength(1);
    expect(r.interrupts[0]?.body.heard_text).toBe("The Pro plan costs twenty dollars. It");
    expect(r.store.getState().conversation.activeTurnId).toBeNull();

    // The utterance that caused the barge-in is then sent as its own voice turn.
    r.recognition().say("hold on what about the team plan", true);
    await settle();
    expect(r.requests).toHaveLength(2);
    expect(r.requests[1]).toMatchObject({ message: "hold on what about the team plan", channel: "voice" });
  });

  it("ignores the assistant's own voice coming back through the microphone", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "tell me about plans");
    r.streams[0]?.emit(delta("The Pro plan costs twenty dollars. More text"));
    r.synth.play(0);
    const cancelledBefore = r.synth.cancelled;

    r.recognition().say("the pro plan costs twenty dollars", false);
    r.recognition().say("the pro plan costs twenty dollars", true);
    await flush();
    expect(r.synth.cancelled).toBe(cancelledBefore);
    expect(r.requests).toHaveLength(1);
    expect(r.interrupts).toHaveLength(0);
    expect(r.controller.getModel().state).toBe("speaking");
  });

  it("still ignores the tail of an echo that arrives just after speech ended", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("Your plan renews on March third."));
    r.streams[0]?.emit({ ...eventOf("policy_answer", "message.completed"), turn_id: "t1" });
    r.streams[0]?.end();
    await flush();
    r.synth.play(0, { finish: true });
    expect(r.controller.getModel().state).toBe("listening");

    r.recognition().say("your plan renews on march third", true);
    await flush();
    expect(r.requests).toHaveLength(1);
  });

  it("sends the interrupt with the right text when the stream already finished", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("Short answer here. And a second sentence follows"));
    r.streams[0]?.emit({ ...eventOf("policy_answer", "message.completed"), turn_id: "t1" });
    r.streams[0]?.end();
    await flush();
    r.synth.play(0, { finish: true });
    r.synth.play(1);

    r.recognition().say("stop stop stop", false);
    await flush();
    expect(r.interrupts).toHaveLength(1);
    expect(r.interrupts[0]?.body).toMatchObject({ heard_text: "Short answer here." });
  });

  it("the stop button interrupts and keeps listening", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("A sentence is spoken now. Another one"));
    r.synth.play(0, { reached: 11 });

    r.controller.stop();
    await settle();
    expect(r.controller.getModel().state).toBe("listening");
    expect(r.synth.cancelled).toBeGreaterThan(0);
    expect(r.interrupts[0]?.body.heard_text).toBe("A sentence");
    expect(r.recognition().aborted).toBe(false);
  });

  it("a final transcript while still thinking replaces the turn", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "first question");
    r.recognition().say("no I meant the second one", true);
    await settle();
    expect(r.interrupts[0]?.body.heard_text).toBe("");
    expect(r.requests.map((request) => request.message)).toEqual(["first question", "no I meant the second one"]);
  });
});

describe("endpointing", () => {
  it("waits for a silence before sending, and merges a pause-split utterance into one turn", async () => {
    expect(ENDPOINT_SILENCE_MS).toBe(1200);
    vi.useFakeTimers();
    const r = rig({}, undefined, {});
    await listening(r);

    r.recognition().say("I want to check", true); // a short pause finalises the first part
    await vi.advanceTimersByTimeAsync(ENDPOINT_SILENCE_MS - 200);
    expect(r.requests).toHaveLength(0);
    r.recognition().say("my", false); // new speech restarts the silence timer
    expect(r.controller.getModel()).toMatchObject({ state: "listening", interim: "I want to check my" });
    await vi.advanceTimersByTimeAsync(ENDPOINT_SILENCE_MS - 200);
    r.recognition().say("my refund", true);
    expect(r.controller.getModel().interim).toBe("I want to check my refund");
    await vi.advanceTimersByTimeAsync(ENDPOINT_SILENCE_MS - 1);
    expect(r.requests).toHaveLength(0);

    await vi.advanceTimersByTimeAsync(1);
    expect(r.requests).toHaveLength(1);
    expect(r.requests[0]).toMatchObject({ message: "I want to check my refund", channel: "voice" });
  });
});

describe("echo guard on speakers", () => {
  it("drops a blend of an earlier answer and its replacement, even after a reset", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "which email is on my account");
    r.streams[0]?.emit(delta("I can't see your account email until you verify it. Then"));
    r.synth.play(0);
    r.streams[0]?.emit(
      delta("I don't have enough information to identify which email is on your account. Could you", true),
    );
    r.synth.play(1);
    const cancelledBefore = r.synth.cancelled;

    const blended =
      "I can't see your account email until you I don't have enough information to identify which email is on your account";
    r.recognition().say(blended, false);
    expect(r.controller.getModel().interim).toBe("");
    r.recognition().say(blended, true);
    await flush();
    expect(r.synth.cancelled).toBe(cancelledBefore);
    expect(r.requests).toHaveLength(1);
    expect(r.interrupts).toHaveLength(0);
    expect(r.controller.getModel()).toMatchObject({ state: "speaking", interim: "" });
  });

  it("needs two new words to barge in while the assistant is speaking", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "tell me about plans");
    r.streams[0]?.emit(delta("The Pro plan costs twenty dollars. More text"));
    r.synth.play(0, { reached: 4 });

    r.recognition().say("okay", false);
    r.recognition().say("the pro plan okay", false);
    await flush();
    expect(r.interrupts).toHaveLength(0);
    expect(r.controller.getModel().state).toBe("speaking");

    r.recognition().say("wait which team plan", false);
    await settle();
    expect(r.interrupts).toHaveLength(1);
    expect(r.controller.getModel()).toMatchObject({ state: "listening", interim: "wait which team plan" });
  });

  it("checks transcripts against the record during the grace period only", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(1_000_000);
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("Your plan renews on March third."));
    r.streams[0]?.emit({ ...eventOf("policy_answer", "message.completed"), turn_id: "t1" });
    r.streams[0]?.end();
    await flush();
    r.synth.play(0, { finish: true });

    now.mockReturnValue(1_000_000 + ECHO_GRACE_MS - 100);
    r.recognition().say("your plan renews on march third", true);
    await flush();
    expect(r.requests).toHaveLength(1);

    now.mockReturnValue(1_000_000 + ECHO_GRACE_MS + 100);
    r.recognition().say("my plan renews on march third right", true);
    await flush();
    expect(r.requests).toHaveLength(2);
  });

  it("Escape stops the reply while it is spoken", async () => {
    const r = rig();
    await listening(r);
    expect(r.controller.onKey("Escape")).toBe(false); // nothing to stop
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("A sentence is spoken now. Another one"));
    r.synth.play(0, { reached: 11 });

    expect(r.controller.onKey("Enter")).toBe(false);
    expect(r.controller.onKey("Escape")).toBe(true);
    await settle();
    expect(r.interrupts[0]?.body.heard_text).toBe("A sentence");
    expect(r.controller.getModel().state).toBe("listening");
  });

  it("never shows an error for a request it aborted", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "first question");
    r.recognition().say("no I meant the second one", true);
    await settle();
    const first = r.store.getState().conversation.turns[0];
    expect(first?.error).toBeNull();
    expect(first?.phase).toBe("interrupted");
    expect(r.store.getState().conversation.banner).toBeNull();
  });
});

describe("failure paths", () => {
  it("is unsupported without a recogniser and never opens the microphone", async () => {
    const getUserMedia = vi.fn();
    const r = rig({ Recognition: null, getUserMedia: getUserMedia as VoiceEnvironment["getUserMedia"] });
    expect(r.controller.getModel()).toMatchObject({ state: "unsupported" });
    expect(r.controller.getModel().unsupportedReason).toMatch(/Chrome, Edge, or Safari/);
    await r.controller.enable();
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(r.controller.getModel().state).toBe("unsupported");
  });

  it("is unsupported without speech synthesis or a microphone API", () => {
    expect(rig({ synth: null }).controller.getModel().state).toBe("unsupported");
    const insecure = rig({ getUserMedia: null });
    expect(insecure.controller.getModel().unsupportedReason).toMatch(/HTTPS or localhost/);
  });

  it("reports a denied microphone permission and works again once allowed", async () => {
    let allow = false;
    const r = rig({}, async () => {
      if (!allow) {
        throw new DOMException("denied", "NotAllowedError");
      }
      return { getTracks: () => [] } as unknown as MediaStream;
    });
    await r.controller.enable();
    expect(r.controller.getModel()).toMatchObject({ state: "error", error: { code: "permission-denied", fatal: true } });
    expect(r.controller.getModel().error?.message).toMatch(/Allow it for this site/);
    expect(FakeRecognition.instances).toHaveLength(0);

    allow = true;
    await r.controller.enable();
    expect(r.controller.getModel()).toMatchObject({ state: "listening", error: null });
  });

  it("reports a missing microphone", async () => {
    const r = rig({}, async () => {
      throw new DOMException("none", "NotFoundError");
    });
    await r.controller.enable();
    expect(r.controller.getModel().error?.code).toBe("no-microphone");
  });

  it("turns voice off and releases the microphone when recognition is blocked", async () => {
    const r = rig();
    await listening(r);
    r.recognition().fail("not-allowed");
    expect(r.controller.getModel()).toMatchObject({ state: "error", error: { code: "permission-denied" } });
    expect(r.tracks[0]?.stop).toHaveBeenCalled();
    expect(r.closeContext).toHaveBeenCalled();
  });

  it("explains no speech, keeps listening, and clears the message", async () => {
    vi.useFakeTimers();
    const r = rig();
    await r.controller.enable();
    r.recognition().fail("no-speech");
    expect(r.controller.getModel()).toMatchObject({ state: "error", error: { code: "no-speech", fatal: false } });
    await vi.advanceTimersByTimeAsync(3000);
    expect(r.controller.getModel()).toMatchObject({ state: "listening", error: null });

    r.recognition().fail("no-speech");
    r.recognition().say("hello", false);
    expect(r.controller.getModel()).toMatchObject({ state: "listening", error: null, interim: "hello" });
  });

  it("recovers from a network error, and gives up after repeated failures", async () => {
    vi.useFakeTimers();
    const r = rig();
    await r.controller.enable();
    r.recognition().fail("network");
    expect(r.controller.getModel().error).toMatchObject({ code: "network", fatal: false });
    r.recognition().onend?.();
    await vi.advanceTimersByTimeAsync(3000);
    expect(FakeRecognition.instances.length).toBeGreaterThan(1);
    expect(r.controller.getModel().state).toBe("listening");

    for (let attempt = 0; attempt < 3; attempt += 1) {
      r.recognition().fail("network");
    }
    expect(r.controller.getModel()).toMatchObject({ state: "error", error: { code: "network", fatal: true } });
    expect(r.tracks[0]?.stop).toHaveBeenCalled();
  });

  it("ignores routine aborts", async () => {
    const r = rig();
    await listening(r);
    r.recognition().fail("aborted");
    expect(r.controller.getModel().state).toBe("listening");
  });
});

describe("cleanup", () => {
  it("releases the microphone and audio context and silences speech when turned off", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("Talking right now. More"));
    r.synth.play(0, { reached: 0 });

    r.controller.disable();
    await flush();
    expect(r.controller.getModel().state).toBe("idle");
    expect(r.tracks[0]?.stop).toHaveBeenCalled();
    expect(r.closeContext).toHaveBeenCalled();
    expect(r.controller.getAnalyser()).toBeNull();
    expect(r.synth.cancelled).toBeGreaterThan(0);
    expect(r.interrupts).toHaveLength(1);
    expect(r.recognition().aborted).toBe(true);
  });

  it("dispose releases everything and stops listening to the store", async () => {
    const r = rig();
    await listening(r);
    r.controller.dispose();
    expect(r.tracks[0]?.stop).toHaveBeenCalled();
    expect(r.closeContext).toHaveBeenCalled();
    const listener = vi.fn();
    r.controller.subscribe(listener);
    r.store.getState().subscribeEvents(() => undefined)();
    expect(listener).not.toHaveBeenCalled();
  });

  it("abandons a microphone prompt that was answered after voice was turned off", async () => {
    let resolve: (stream: MediaStream) => void = () => undefined;
    const r = rig({}, () => new Promise<MediaStream>((done) => (resolve = done)));
    const pending = r.controller.enable();
    r.controller.disable();
    resolve({ getTracks: () => r.tracks } as unknown as MediaStream);
    await pending;
    expect(r.tracks[0]?.stop).toHaveBeenCalled();
    expect(r.controller.getModel().state).toBe("idle");
    expect(FakeRecognition.instances).toHaveLength(0);
  });

  it("does not talk over a typed turn", async () => {
    const r = rig();
    await listening(r);
    await startTurn(r, "hello");
    r.streams[0]?.emit(delta("Voice reply is playing. More"));
    r.synth.play(0);
    r.streams[0]?.emit({ ...started(), channel: "chat" });
    expect(r.synth.cancelled).toBeGreaterThan(0);
    expect(r.controller.getModel().state).toBe("listening");
  });
});
