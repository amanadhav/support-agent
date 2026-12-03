/**
 * Echo guard. The browser recogniser listens to the same microphone the speakers leak into,
 * so the assistant's own voice comes back as "user speech". On speakers the recogniser
 * often blends several things the assistant said (a first draft and its replacement, the
 * end of one sentence and the start of the next), so recognised text is compared with a
 * rolling record of everything the assistant spoke or queued recently, not only with the
 * sentence being spoken now.
 */

export function tokenize(text: string): string[] {
  return text
    .toLowerCase()
    .replace(/['’]/g, "")
    .replace(/[^\p{L}\p{N}\s]/gu, " ")
    .split(/\s+/)
    .filter(Boolean);
}

function bigrams(words: readonly string[]): string[] {
  return words.slice(1).map((word, index) => `${words[index]} ${word}`);
}

/** Share of `items` for which `has` is true. */
function coverage(items: readonly string[], has: (item: string) => boolean): number {
  return items.length === 0 ? 0 : items.filter(has).length / items.length;
}

function editDistance(a: string, b: string): number {
  let previous = Array.from({ length: b.length + 1 }, (_, index) => index);
  for (let i = 1; i <= a.length; i += 1) {
    const row = [i];
    for (let j = 1; j <= b.length; j += 1) {
      const swap = (previous[j - 1] as number) + (a[i - 1] === b[j - 1] ? 0 : 1);
      row.push(Math.min(swap, (previous[j] as number) + 1, (row[j - 1] as number) + 1));
    }
    previous = row;
  }
  return previous[b.length] as number;
}

function sharedPrefix(a: string, b: string): number {
  let length = 0;
  while (length < a.length && length < b.length && a[length] === b[length]) {
    length += 1;
  }
  return length;
}

/**
 * True when the recogniser could have heard `a` where the speakers said `b`. Speech played
 * through speakers comes back distorted: "bro" for "Pro", "charging" for "charges". Words
 * of three letters or more match on one changed letter (two from six letters up), and
 * longer words also match when they share a stem of four letters.
 */
export function soundsAlike(a: string, b: string): boolean {
  if (a === b) {
    return true;
  }
  const shorter = Math.min(a.length, b.length);
  if (shorter < 3) {
    return false;
  }
  if (shorter >= 4 && sharedPrefix(a, b) >= 4) {
    return true;
  }
  const allowed = shorter >= 6 ? 2 : 1;
  return Math.abs(a.length - b.length) <= allowed && editDistance(a, b) <= allowed;
}

/** Word lookup that tolerates the recogniser mishearing what the speakers said. */
class FuzzyWords {
  private readonly exact: Set<string>;
  private readonly fuzzy: string[];
  private readonly cache = new Map<string, boolean>();

  constructor(words: readonly string[]) {
    this.exact = new Set(words);
    this.fuzzy = [...this.exact].filter((word) => word.length >= 3);
  }

  has = (word: string): boolean => {
    if (this.exact.has(word)) {
      return true;
    }
    let known = this.cache.get(word);
    if (known === undefined) {
      known = word.length >= 3 && this.fuzzy.some((candidate) => soundsAlike(candidate, word));
      this.cache.set(word, known);
    }
    return known;
  };
}

/** Share of words and of adjacent word pairs that must come from the reference. */
export const ECHO_THRESHOLD = 0.6;

/**
 * True when `heard` is probably the assistant's own speech. Single words and adjacent
 * pairs are both compared (case, punctuation, and one-letter slips ignored) and their
 * shares averaged: a customer saying "what about my account email" shares a few words with
 * an answer about the account email but few consecutive pairs, while a blend of two
 * spoken answers shares nearly all of both. A single word counts as echo only when it was
 * spoken.
 */
export function isEcho(heard: string, spoken: string, threshold = ECHO_THRESHOLD): boolean {
  const words = tokenize(heard);
  if (words.length === 0) {
    return true;
  }
  const spokenWords = tokenize(spoken);
  if (spokenWords.length === 0) {
    return false;
  }
  const vocabulary = new FuzzyWords(spokenWords);
  if (words.length === 1) {
    return vocabulary.has(words[0] as string);
  }
  const pairs = new Set(bigrams(spokenWords));
  const pairShare = coverage(bigrams(words), (pair) => {
    if (pairs.has(pair)) {
      return true;
    }
    const [first = "", second = ""] = pair.split(" ");
    return [...pairs].some((known) => {
      const [a = "", b = ""] = known.split(" ");
      return soundsAlike(a, first) && soundsAlike(b, second);
    });
  });
  const wordShare = coverage(words, vocabulary.has);
  return (pairShare + wordShare) / 2 >= threshold;
}

/** Words of `heard` that the assistant did not say: the evidence for a real barge-in. */
export function novelWords(heard: string, spoken: string): string[] {
  const vocabulary = new FuzzyWords(tokenize(spoken));
  return tokenize(heard).filter((word) => !vocabulary.has(word));
}

/** Said on their own, these stop the reply and are not sent as a question. */
const STOP_WORDS = new Set(["stop", "wait", "pause", "quiet", "enough"]);
const STOP_FILLERS = new Set(["please", "ok", "okay", "hold", "on", "now", "talking", "it", "just", "hey"]);

/** True for "stop", "wait, stop", "okay stop please": a command to the speaker, not a question. */
export function isStopCommand(text: string): boolean {
  const words = tokenize(text);
  return (
    words.some((word) => STOP_WORDS.has(word)) &&
    words.every((word) => STOP_WORDS.has(word) || STOP_FILLERS.has(word))
  );
}

/** How much of the end of the recognised text decides whether the customer is talking. */
const BARGE_IN_TAIL = 6;

export type BargeIn = "none" | "speech" | "command";

/**
 * Whether `heard`, recognised while a reply is under way, is the customer cutting in.
 * The recogniser keeps appending to one long result while the speakers play, so only the
 * latest words are judged: `minWords` of them must be words the assistant did not say.
 * A short utterance with nothing of the assistant in it also counts, and so does a stop
 * word the assistant did not say.
 */
export function bargeIn(heard: string, spoken: string, minWords: number): BargeIn {
  const words = tokenize(heard);
  const vocabulary = new FuzzyWords(tokenize(spoken));
  const novel = words.map((word) => !vocabulary.has(word));
  const lastThree = Math.max(0, words.length - 3);
  if (words.some((word, index) => index >= lastThree && novel[index] && STOP_WORDS.has(word))) {
    return isStopCommand(words.filter((_, index) => novel[index]).join(" ")) ? "command" : "speech";
  }
  if (novel.slice(-BARGE_IN_TAIL).filter(Boolean).length >= minWords) {
    return "speech";
  }
  if (words.length >= 2 && words.length < minWords && novel.every(Boolean)) {
    return "speech";
  }
  return "none";
}

/**
 * `heard` without the assistant's own words at its start. A barge-in is often recognised
 * together with the sentence it cut into ("for pro charges can you hear me"): everything
 * before the first word the assistant did not say is dropped, when that is two words or
 * more. Returns an empty string when no word is the customer's.
 */
export function withoutLeadingEcho(heard: string, spoken: string): string {
  const vocabulary = new FuzzyWords(tokenize(spoken));
  const parts = heard.trim().split(/\s+/).filter(Boolean);
  const first = parts.findIndex((part) => tokenize(part).some((word) => !vocabulary.has(word)));
  if (first === -1) {
    return "";
  }
  return first >= 2 ? parts.slice(first).join(" ") : parts.join(" ");
}

/**
 * Everything the assistant spoke or queued for speech in the last `windowMs`, including
 * sentences that were cancelled or replaced by a reset before they were spoken: the
 * speakers may already have played part of them.
 */
export class EchoRecord {
  private entries: { text: string; at: number }[] = [];

  constructor(private readonly windowMs: number) {}

  add(text: string, now: number): void {
    if (text.trim() !== "") {
      this.prune(now);
      this.entries.push({ text, at: now });
    }
  }

  /** The recorded text still inside the window. */
  text(now: number): string {
    this.prune(now);
    return this.entries.map((entry) => entry.text).join(" ");
  }

  isEcho(heard: string, now: number): boolean {
    return isEcho(heard, this.text(now));
  }

  novelWords(heard: string, now: number): string[] {
    return novelWords(heard, this.text(now));
  }

  bargeIn(heard: string, now: number, minWords: number): BargeIn {
    return bargeIn(heard, this.text(now), minWords);
  }

  withoutLeadingEcho(heard: string, now: number): string {
    return withoutLeadingEcho(heard, this.text(now));
  }

  clear(): void {
    this.entries = [];
  }

  private prune(now: number): void {
    this.entries = this.entries.filter((entry) => now - entry.at <= this.windowMs);
  }
}
