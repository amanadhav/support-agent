/**
 * Echo guard. The browser recogniser listens to the same microphone the speakers leak into,
 * so the assistant's own voice comes back as "user speech". Text that mostly repeats words
 * being spoken is ignored; anything else is a real interruption.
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

/** Share of `items` that appear in `reference`. */
function coverage(items: readonly string[], reference: ReadonlySet<string>): number {
  return items.length === 0 ? 0 : items.filter((item) => reference.has(item)).length / items.length;
}

/**
 * True when `heard` is probably the assistant's own speech. Word order matters: a customer
 * saying "wait what about the refund" shares many single words with an answer about refunds
 * but few consecutive pairs, so adjacent pairs carry the decision. A single word counts as
 * echo only when it is one of the spoken words. Recognisers garble echoes, hence the second,
 * looser test on longer phrases.
 */
export function isEcho(heard: string, spoken: string, threshold = 0.6): boolean {
  const words = tokenize(heard);
  if (words.length === 0) {
    return true;
  }
  const spokenWords = tokenize(spoken);
  if (spokenWords.length === 0) {
    return false;
  }
  const wordSet = new Set(spokenWords);
  if (words.length === 1) {
    return wordSet.has(words[0] as string);
  }
  if (coverage(bigrams(words), new Set(bigrams(spokenWords))) >= threshold) {
    return true;
  }
  return words.length >= 4 && coverage(words, wordSet) >= 0.9;
}
