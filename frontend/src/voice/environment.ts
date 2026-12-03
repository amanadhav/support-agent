/**
 * The browser pieces voice mode needs, behind small interfaces. The real implementations
 * come from `browserEnvironment()`; tests pass fakes, so no global has to be stubbed.
 */

/** The subset of SpeechRecognition used here. Not in lib.dom for every TypeScript target. */
export interface RecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onstart: (() => void) | null;
  onresult: ((event: RecognitionResultEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

export interface RecognitionResultEvent {
  resultIndex: number;
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
}

export type RecognitionConstructor = new () => RecognitionLike;

export interface VoiceEnvironment {
  Recognition: RecognitionConstructor | null;
  synth: SpeechSynthesis | null;
  Utterance: typeof SpeechSynthesisUtterance | null;
  /** Null when the page has no microphone API (an insecure context, for example). */
  getUserMedia: ((constraints: MediaStreamConstraints) => Promise<MediaStream>) | null;
  createAudioContext: (() => AudioContext) | null;
}

export type SupportCheck = { supported: true } | { supported: false; reason: string };

export function checkSupport(env: VoiceEnvironment): SupportCheck {
  if (!env.Recognition) {
    return {
      supported: false,
      reason: "Voice mode needs speech recognition, which this browser does not offer. Try Chrome, Edge, or Safari.",
    };
  }
  if (!env.synth || !env.Utterance) {
    return { supported: false, reason: "Voice mode needs speech synthesis, which this browser does not offer." };
  }
  if (!env.getUserMedia) {
    return { supported: false, reason: "Voice mode needs microphone access, which requires HTTPS or localhost." };
  }
  return { supported: true };
}

export function browserEnvironment(): VoiceEnvironment {
  const w = window as unknown as {
    SpeechRecognition?: RecognitionConstructor;
    webkitSpeechRecognition?: RecognitionConstructor;
    webkitAudioContext?: typeof AudioContext;
  };
  const media = typeof navigator !== "undefined" ? navigator.mediaDevices : undefined;
  const AudioContextCtor = window.AudioContext ?? w.webkitAudioContext;
  return {
    Recognition: w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null,
    synth: "speechSynthesis" in window ? window.speechSynthesis : null,
    Utterance: typeof SpeechSynthesisUtterance === "undefined" ? null : SpeechSynthesisUtterance,
    getUserMedia: media?.getUserMedia ? (constraints) => media.getUserMedia(constraints) : null,
    createAudioContext: AudioContextCtor ? () => new AudioContextCtor() : null,
  };
}

/** Splits one recognition event into the interim and the final text it carries. */
export function readResults(event: RecognitionResultEvent): { interim: string; final: string } {
  let interim = "";
  let final = "";
  for (let index = event.resultIndex; index < event.results.length; index += 1) {
    const result = event.results[index];
    if (!result) {
      continue;
    }
    if (result.isFinal) {
      final += result[0].transcript;
    } else {
      interim += result[0].transcript;
    }
  }
  return { interim: interim.trim(), final: final.trim() };
}
