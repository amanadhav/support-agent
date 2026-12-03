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

/** Edit distance of at most one, for recogniser slips such as "plans" for "plan". */
function nearlyEqual(a: string, b: string): boolean {
  if (a === b) {
    return true;
  }
  if (Math.min(a.length, b.length) < 4 || Math.abs(a.length - b.length) > 1) {
    return false;
  }
  let i = 0;
  let j = 0;
  let edits = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      i += 1;
      j += 1;
      continue;
    }
    edits += 1;
    if (edits > 1) {
      return false;
    }
    if (a.length > b.length) {
      i += 1;
    } else if (b.length > a.length) {
      j += 1;
    } else {
      i += 1;
      j += 1;
    }
  }
  return edits + (a.length - i) + (b.length - j) <= 1;
}

/** Word lookup that tolerates one-letter recogniser slips on longer words. */
class FuzzyWords {
  private readonly exact: Set<string>;
  private readonly long: string[];

  constructor(words: readonly string[]) {
    this.exact = new Set(words);
    this.long = [...this.exact].filter((word) => word.length >= 4);
  }

  has = (word: string): boolean =>
    this.exact.has(word) || (word.length >= 4 && this.long.some((known) => nearlyEqual(known, word)));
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
      return nearlyEqual(a, first) && nearlyEqual(b, second);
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

  clear(): void {
    this.entries = [];
  }

  private prune(now: number): void {
    this.entries = this.entries.filter((entry) => now - entry.at <= this.windowMs);
  }
}
