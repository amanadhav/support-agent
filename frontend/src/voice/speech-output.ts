/**
 * Sentence-by-sentence speech output on top of speechSynthesis. Each sentence is its own
 * utterance, queued as soon as it is complete, so speech starts while the reply streams.
 */

import { SpokenTracker } from "./spoken-tracker";

export interface SpeechOutputEvents {
  /** The first sentence of a burst was queued. */
  onActive(): void;
  /** Everything queued has been spoken (not called after `cancel`). */
  onIdle(): void;
}

export interface SpeechOutputOptions {
  lang?: string;
  rate?: number;
}

export class SpeechOutput {
  readonly tracker = new SpokenTracker();
  /** Chrome can garbage collect an utterance before its end event fires. */
  private readonly live = new Set<SpeechSynthesisUtterance>();

  constructor(
    private readonly synth: SpeechSynthesis,
    private readonly Utterance: typeof SpeechSynthesisUtterance,
    private readonly events: SpeechOutputEvents,
    private readonly options: SpeechOutputOptions = {},
  ) {}

  get busy(): boolean {
    return this.tracker.busy;
  }

  get heardText(): string {
    return this.tracker.heardText();
  }

  get echoReference(): string {
    return this.tracker.echoReference();
  }

  /** Queue plain text (already stripped of markdown) to be spoken. */
  speak(text: string): void {
    const clean = text.trim();
    if (clean === "") {
      return;
    }
    const wasBusy = this.tracker.busy;
    const id = this.tracker.enqueue(clean);
    const utterance = new this.Utterance(clean);
    utterance.lang = this.options.lang ?? "en-US";
    utterance.rate = this.options.rate ?? 1.03;
    const voice = this.pickVoice(utterance.lang);
    if (voice) {
      utterance.voice = voice;
    }
    this.live.add(utterance);
    utterance.onstart = () => this.tracker.start(id);
    utterance.onboundary = (event) => {
      if (event.name === undefined || event.name === "word") {
        this.tracker.boundary(id, event.charIndex);
      }
    };
    utterance.onend = () => this.settle(utterance, id, true);
    // A cancelled utterance reports an error too. It is no longer tracked then, so it is ignored.
    utterance.onerror = () => this.settle(utterance, id, false);
    this.synth.speak(utterance);
    if (!wasBusy) {
      this.events.onActive();
    }
  }

  /** Stops speaking at once and forgets the queue. What was heard stays in `heardText`. */
  cancel(): void {
    this.tracker.cancelPending();
    this.live.clear();
    this.synth.cancel();
  }

  /** Stops speaking and forgets everything, heard text included. */
  reset(): void {
    this.cancel();
    this.tracker.clear();
  }

  private settle(utterance: SpeechSynthesisUtterance, id: number, completed: boolean): void {
    if (!this.live.delete(utterance) || !this.tracker.has(id)) {
      return;
    }
    if (completed) {
      this.tracker.finish(id);
    } else {
      this.tracker.cancelPending();
    }
    if (!this.tracker.busy) {
      this.events.onIdle();
    }
  }

  private pickVoice(lang: string): SpeechSynthesisVoice | undefined {
    const voices = this.synth.getVoices();
    const base = lang.slice(0, 2).toLowerCase();
    const matching = voices.filter((voice) => voice.lang.toLowerCase().startsWith(base));
    const exact = matching.filter((voice) => voice.lang.replace("_", "-").toLowerCase() === lang.toLowerCase());
    return (
      exact.find((voice) => /natural|google|samantha|aria|jenny/i.test(voice.name)) ??
      matching.find((voice) => voice.default) ??
      matching[0]
    );
  }
}
