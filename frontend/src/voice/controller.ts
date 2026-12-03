/**
 * Voice mode controller: the effects around the state machine. It owns the microphone, the
 * recogniser, and the speaker, listens to the chat store's event stream, and sends voice
 * turns through the same store action as typed messages. React-free so it can be tested
 * with fake browser APIs; `use-voice.ts` is the thin hook around it.
 */

import type { AgentEvent } from "@/contract/protocol";
import type { ChatStoreApi } from "@/state/store";

import { EchoRecord, isStopCommand } from "./echo-guard";
import { checkSupport, readResults, type RecognitionLike, type VoiceEnvironment } from "./environment";
import {
  INITIAL_VOICE_MODEL,
  voiceReducer,
  type VoiceError,
  type VoiceEvent,
  type VoiceModel,
} from "./machine";
import { SpeechOutput } from "./speech-output";
import { SentenceChunker, stripForSpeech } from "./speech-text";

/** After the assistant stops, its last words may still arrive from the recogniser. */
export const ECHO_GRACE_MS = 2500;
/**
 * How long everything the assistant spoke or queued stays in the echo record. A reply is
 * queued within a second or two but can take a minute to speak, so this covers a long one.
 */
export const ECHO_WINDOW_MS = 90_000;
/** After the stop button, recognised speech is ignored this long: it is the reply's tail. */
export const STOP_DEAF_MS = 1500;
/**
 * Endpointing: an utterance is sent once this long has passed with no new speech, interim
 * or final. Recognisers finalise a segment at every short pause, so the first final result
 * is often only the start of what the customer is saying.
 */
export const ENDPOINT_SILENCE_MS = 1200;
/** Words, not heard from the assistant, that a barge-in needs while a reply is under way. */
export const BARGE_IN_MIN_WORDS = 3;
/** A recoverable error message stays this long unless the customer speaks first. */
const ERROR_CLEAR_MS = 2500;
const RESTART_DELAY_MS = 250;
const MAX_NETWORK_FAILURES = 3;

const ERRORS = {
  permission: {
    code: "permission-denied",
    message: "Microphone access is blocked. Allow it for this site in your browser settings, then turn voice on again.",
    fatal: true,
  },
  noMicrophone: {
    code: "no-microphone",
    message: "No microphone was found. Connect one, then turn voice on again.",
    fatal: true,
  },
  noSpeech: {
    code: "no-speech",
    message: "No speech detected. Speak when you are ready, voice mode is still listening.",
    fatal: false,
  },
  network: {
    code: "network",
    message: "Speech recognition lost its connection. Retrying. You can type your message meanwhile.",
    fatal: false,
  },
  networkDown: {
    code: "network",
    message: "Speech recognition is unavailable right now. Check your connection, then turn voice on again.",
    fatal: true,
  },
  generic: {
    code: "recognition",
    message: "Speech recognition stopped unexpectedly. Retrying.",
    fatal: false,
  },
} satisfies Record<string, VoiceError>;

function mediaError(error: unknown): VoiceError {
  // Matched by name: a DOMException from another realm is not an Error instance.
  const name = typeof error === "object" && error !== null && "name" in error ? String(error.name) : "";
  if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
    return ERRORS.permission;
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") {
    return ERRORS.noMicrophone;
  }
  return {
    code: "recognition",
    message: "The microphone could not be opened. Close other apps that use it, then turn voice on again.",
    fatal: true,
  };
}

export interface VoiceTiming {
  /** Silence before an utterance is sent. Defaults to `ENDPOINT_SILENCE_MS`. */
  endpointMs?: number;
}

export class VoiceController {
  private model: VoiceModel = INITIAL_VOICE_MODEL;
  private readonly listeners = new Set<() => void>();
  private readonly output: SpeechOutput | null;
  private readonly chunker = new SentenceChunker();
  private readonly echo = new EchoRecord(ECHO_WINDOW_MS);
  private readonly endpointMs: number;
  /** Final segments of the utterance in progress, sent together after a silence. */
  private pending: string[] = [];
  /** Part of the utterance in progress was recognised while a reply was playing. */
  private tainted = false;
  /** Recognised speech is ignored until this time (after the stop button). */
  private deafUntil = 0;
  private endpointTimer: ReturnType<typeof setTimeout> | undefined;
  private readonly unsubscribeEvents: () => void;

  private stream: MediaStream | null = null;
  private audioContext: AudioContext | null = null;
  private analyserNode: AnalyserNode | null = null;
  private recognition: RecognitionLike | null = null;
  private restartTimer: ReturnType<typeof setTimeout> | undefined;
  private errorTimer: ReturnType<typeof setTimeout> | undefined;
  private enabled = false;
  /** Bumped by every enable and teardown, so a slow microphone prompt can tell it was overtaken. */
  private generation = 0;
  private networkFailures = 0;
  /** The microphone prompt is open. */
  private starting = false;

  /** The voice turn in flight (its token), from sending until it is spoken or interrupted. */
  private turn: number | null = null;
  private turnCounter = 0;
  private streamDone = false;
  private messageId: string | null = null;
  private lastSpokenAt = Number.NEGATIVE_INFINITY;
  /** The interrupt call of the last barge-in, until the server has answered. */
  private interrupting: Promise<void> | null = null;

  constructor(
    private readonly store: ChatStoreApi,
    private readonly env: VoiceEnvironment,
    timing: VoiceTiming = {},
  ) {
    this.endpointMs = timing.endpointMs ?? ENDPOINT_SILENCE_MS;
    const support = checkSupport(env);
    if (!support.supported) {
      this.model = voiceReducer(this.model, { type: "unsupported", reason: support.reason });
    }
    this.output =
      env.synth && env.Utterance
        ? new SpeechOutput(env.synth, env.Utterance, {
            onActive: () => this.dispatch({ type: "speaking" }),
            onIdle: () => {
              this.lastSpokenAt = Date.now();
              this.maybeFinish();
            },
          })
        : null;
    this.unsubscribeEvents = store.getState().subscribeEvents((event) => this.onAgentEvent(event));
  }

  // ------------------------------------------------------------------ observable model

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getModel = (): VoiceModel => this.model;

  /** The microphone analyser for the waveform, while voice mode is on. */
  getAnalyser = (): AnalyserNode | null => this.analyserNode;

  private dispatch(event: VoiceEvent): void {
    const next = voiceReducer(this.model, event);
    if (next !== this.model) {
      this.model = next;
      for (const listener of [...this.listeners]) {
        listener();
      }
    }
  }

  // ------------------------------------------------------------------ on and off

  toggle(): void {
    if (this.enabled) {
      this.disable();
    } else {
      void this.enable();
    }
  }

  async enable(): Promise<void> {
    if (this.enabled || this.model.state === "unsupported" || this.starting) {
      return;
    }
    const getUserMedia = this.env.getUserMedia;
    if (!getUserMedia) {
      return;
    }
    const generation = ++this.generation;
    this.starting = true;
    let stream: MediaStream;
    try {
      // The recogniser opens its own capture, so this stream mainly provides the waveform.
      // Echo cancellation and noise suppression are still requested for the capture path.
      stream = await getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (error) {
      if (generation === this.generation) {
        this.starting = false;
        this.dispatch({ type: "failed", error: mediaError(error) });
      }
      return;
    }
    if (generation !== this.generation) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    this.starting = false;
    this.stream = stream;
    this.openAnalyser(stream);
    this.enabled = true;
    this.networkFailures = 0;
    this.dispatch({ type: "enabled" });
    this.env.synth?.getVoices(); // some browsers load the voice list lazily
    this.startRecognition();
  }

  disable(): void {
    this.teardown();
    this.dispatch({ type: "disabled" });
  }

  /** Stops everything and releases the microphone and audio context. Safe to call twice. */
  private teardown(): void {
    this.generation += 1;
    this.starting = false;
    this.enabled = false;
    clearTimeout(this.restartTimer);
    clearTimeout(this.errorTimer);
    clearTimeout(this.endpointTimer);
    this.pending = [];
    this.tainted = false;
    this.deafUntil = 0;
    const recognition = this.recognition;
    this.recognition = null;
    if (recognition) {
      recognition.onresult = recognition.onerror = recognition.onend = recognition.onstart = null;
      try {
        recognition.abort();
      } catch {
        // Already stopped.
      }
    }
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    const context = this.audioContext;
    this.audioContext = null;
    this.analyserNode = null;
    if (context && context.state !== "closed") {
      void context.close().catch(() => undefined);
    }
    this.interrupt();
  }

  /** Releases everything for good. */
  dispose(): void {
    this.teardown();
    this.unsubscribeEvents();
    this.listeners.clear();
  }

  private openAnalyser(stream: MediaStream): void {
    try {
      const context = this.env.createAudioContext?.();
      if (!context) {
        return;
      }
      const analyser = context.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.8;
      context.createMediaStreamSource(stream).connect(analyser);
      if (context.state === "suspended") {
        void context.resume().catch(() => undefined);
      }
      this.audioContext = context;
      this.analyserNode = analyser;
    } catch {
      // The waveform is decoration: voice mode works without it.
    }
  }

  // ------------------------------------------------------------------ recognition

  private startRecognition(): void {
    const Recognition = this.env.Recognition;
    if (!Recognition || !this.enabled) {
      return;
    }
    const recognition = new Recognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = "en-US";
    const current = () => this.recognition === recognition;
    recognition.onresult = (event) => {
      if (current()) {
        this.networkFailures = 0;
        this.onSpeech(readResults(event));
      }
    };
    recognition.onerror = (event) => {
      if (current()) {
        this.onRecognitionError(event.error);
      }
    };
    recognition.onend = () => {
      // Browsers end continuous recognition on silence or a hiccup. Voice mode keeps going.
      if (current() && this.enabled) {
        this.restartTimer = setTimeout(() => this.startRecognition(), RESTART_DELAY_MS * Math.max(1, this.networkFailures * 4));
      }
    };
    this.recognition = recognition;
    try {
      recognition.start();
    } catch {
      // start() throws when a session is still winding down: try again shortly.
      this.restartTimer = setTimeout(() => this.startRecognition(), RESTART_DELAY_MS);
    }
  }

  private onRecognitionError(code: string): void {
    switch (code) {
      case "aborted":
        return;
      case "no-speech":
        // Routine while the assistant is talking or thinking, only worth saying when idle.
        if (this.model.state === "listening") {
          this.fail(ERRORS.noSpeech);
        }
        return;
      case "not-allowed":
      case "service-not-allowed":
        this.fatal(ERRORS.permission);
        return;
      case "audio-capture":
        this.fatal(ERRORS.noMicrophone);
        return;
      case "network":
        this.networkFailures += 1;
        if (this.networkFailures > MAX_NETWORK_FAILURES) {
          this.fatal(ERRORS.networkDown);
        } else {
          this.fail(ERRORS.network);
        }
        return;
      default:
        this.fail(ERRORS.generic);
    }
  }

  /** A recoverable error: shown for a moment while listening continues. */
  private fail(error: VoiceError): void {
    this.dispatch({ type: "failed", error });
    clearTimeout(this.errorTimer);
    this.errorTimer = setTimeout(() => this.dispatch({ type: "recovered" }), ERROR_CLEAR_MS);
  }

  /** An error that ends voice mode. The toggle works again afterwards, no reload needed. */
  private fatal(error: VoiceError): void {
    this.teardown();
    this.dispatch({ type: "failed", error });
  }

  // ------------------------------------------------------------------ what the customer said

  private onSpeech({ interim, final }: { interim: string; final: string }): void {
    const candidate = final || interim;
    if (candidate === "") {
      return;
    }
    const now = Date.now();
    if (now < this.deafUntil) {
      return;
    }
    const underWay = this.replyUnderWay();
    const guarded = underWay || this.echoWindowOpen();
    // The assistant's own voice coming back through the microphone: never a barge-in, never
    // sent. It is dropped and cleared from the live transcript.
    if (guarded && this.echo.isEcho(candidate, now)) {
      this.showLive("");
      return;
    }
    if (underWay) {
      // While a reply is streaming or being spoken, only clear evidence of the customer
      // talking stops it. Anything less is most likely the speakers: keep going.
      const verdict = this.echo.bargeIn(candidate, now, BARGE_IN_MIN_WORDS);
      if (verdict === "none") {
        return;
      }
      this.interrupt(); // barge-in
      if (verdict === "command") {
        // "Stop": the reply stops and nothing is sent.
        this.dropUtterance();
        this.deafUntil = now + STOP_DEAF_MS;
        return;
      }
    }
    if (guarded) {
      this.tainted = true;
    }
    if (final !== "") {
      this.pending.push(final.trim());
      this.showLive("");
    } else {
      this.showLive(interim);
    }
    this.armEndpoint();
  }

  /** The live transcript: final segments waiting to be sent, then the current interim text. */
  private showLive(interim: string): void {
    this.dispatch({ type: "interim", text: [...this.pending, interim.trim()].filter(Boolean).join(" ") });
  }

  /** Any speech restarts the silence timer. Nothing is sent before a final segment arrived. */
  private armEndpoint(): void {
    clearTimeout(this.endpointTimer);
    if (this.pending.length > 0) {
      this.endpointTimer = setTimeout(() => this.endpoint(), this.endpointMs);
    }
  }

  private endpoint(): void {
    let text = this.pending.join(" ").trim();
    const tainted = this.tainted || this.echoWindowOpen();
    this.pending = [];
    this.tainted = false;
    if (text === "" || !this.enabled) {
      return;
    }
    if (tainted) {
      // Recognised while the speakers were playing: the reply's own words are not the
      // customer's. What is left may be nothing, or only "stop".
      const now = Date.now();
      text = this.echo.isEcho(text, now) ? "" : this.echo.withoutLeadingEcho(text, now);
      if (text === "" || isStopCommand(text)) {
        this.showLive("");
        return;
      }
    }
    this.submit(text);
  }

  /** Forgets the utterance in progress, so nothing of it is sent. */
  private dropUtterance(): void {
    clearTimeout(this.endpointTimer);
    this.pending = [];
    this.tainted = false;
    this.showLive("");
  }

  /** A voice turn is streaming or its reply is still being spoken. */
  private replyUnderWay(): boolean {
    return this.turn !== null || (this.output?.busy ?? false);
  }

  private echoWindowOpen(): boolean {
    return (this.output?.busy ?? false) || Date.now() - this.lastSpokenAt < ECHO_GRACE_MS;
  }

  /** A final transcript: interrupt whatever is going on, then send it as a voice turn. */
  private submit(text: string): void {
    // A barge-in already told the server what was heard. The new turn waits for that call,
    // so the cut is applied to the previous reply before the next turn is stored.
    const interrupted = this.turn !== null ? this.interrupt() : this.interrupting;
    const token = ++this.turnCounter;
    this.turn = token;
    this.streamDone = false;
    this.messageId = null;
    this.chunker.reset();
    this.output?.reset();
    this.dispatch({ type: "final", text });
    void (interrupted ?? Promise.resolve()).then(() => this.runTurn(token, text));
  }

  private async runTurn(token: number, text: string): Promise<void> {
    if (this.turn !== token) {
      return; // interrupted or replaced while the previous turn was being stopped
    }
    await this.store.getState().send(text, { channel: "voice" });
    if (this.turn !== token) {
      return;
    }
    this.streamDone = true;
    this.speak(this.chunker.flush());
    this.maybeFinish();
  }

  /**
   * Stops the voice turn and its speech and tells the server what was heard. Used for
   * barge-in, the stop button, and turning voice off. Returns the pending server call, or
   * null when nothing was running.
   */
  private interrupt(): Promise<void> | null {
    const output = this.output;
    if (this.turn === null && !output?.busy) {
      return null;
    }
    const heard = output?.heardText ?? "";
    output?.cancel();
    this.chunker.reset();
    this.turn = null;
    this.lastSpokenAt = Date.now();
    this.dispatch({ type: "interrupted" });
    const call = this.store.getState().interruptSpeech(heard);
    const settled = call.finally(() => {
      if (this.interrupting === settled) {
        this.interrupting = null;
      }
    });
    this.interrupting = settled;
    return call;
  }

  /** The stop button. Also stops a typed reply when voice mode is on. */
  stop(): void {
    // Whatever the microphone picked up so far is most likely the reply itself. Without
    // this it would be sent as a new question a moment after the stop.
    this.dropUtterance();
    this.deafUntil = Date.now() + STOP_DEAF_MS;
    if (this.interrupt() === null) {
      void this.store.getState().stop();
    }
  }

  /** Keyboard interrupt: Escape stops the reply while it is being prepared or spoken. */
  onKey(key: string): boolean {
    if (key !== "Escape" || !this.enabled || !this.replyUnderWay()) {
      return false;
    }
    this.stop();
    return true;
  }

  // ------------------------------------------------------------------ what the assistant says

  private onAgentEvent(event: AgentEvent): void {
    if (event.type === "turn.started" && event.channel !== "voice") {
      // A typed turn started: do not talk over it.
      if (this.output?.busy) {
        this.output.cancel();
        this.dispatch({ type: "interrupted" });
      }
      return;
    }
    if (this.turn === null) {
      return;
    }
    if (event.type === "message.delta") {
      if (this.messageId !== event.message_id || event.reset) {
        // A retry or regeneration: the server discards the earlier text, so does the speaker.
        if (this.messageId !== null) {
          this.output?.reset();
        }
        this.chunker.reset();
        this.messageId = event.message_id;
      }
      this.speak(this.chunker.push(event.text));
    } else if (event.type === "message.completed") {
      this.speak(this.chunker.flush());
      this.maybeFinish();
    }
  }

  private speak(sentences: readonly string[]): void {
    for (const sentence of sentences) {
      const text = stripForSpeech(sentence);
      this.echo.add(text, Date.now()); // recorded even if it is cancelled before it plays
      this.output?.speak(text);
    }
  }

  /** Back to listening once the stream has ended and everything queued has been spoken. */
  private maybeFinish(): void {
    if (this.turn !== null && this.streamDone && !this.output?.busy) {
      this.turn = null;
      this.dispatch({ type: "turn.done" });
    }
  }
}
