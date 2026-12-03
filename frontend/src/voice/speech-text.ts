/**
 * Text preparation for speech: removing what should not be read aloud (markdown syntax and
 * [n] citation markers) and cutting a token stream into sentences that can be spoken while
 * the rest of the reply is still arriving.
 */

const CITATION = /\s*\[\d+(?:\s*[,-]\s*\d+)*\]/g;

/** Plain text for the voice: no markdown syntax, no citation markers, one line. */
export function stripForSpeech(text: string): string {
  return text
    .replace(/```[\s\S]*?(?:```|$)/g, " ") // fenced code, including an unterminated fence
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ") // images
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1") // links keep their label
    .replace(CITATION, "")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/^\s{0,3}#{1,6}\s+/gm, "")
    .replace(/^\s{0,3}>\s?/gm, "")
    .replace(/^\s*(?:[-*+]|\d{1,3}[.)])\s+/gm, "")
    .replace(/^\s*(?:[-*_]\s*){3,}$/gm, " ") // horizontal rules
    .replace(/\|/g, " ") // table cells
    .replace(/(\*{1,3}|_{1,3}|~~)(?=\S)([^*_~\n]*?\S)\1/g, "$2") // emphasis pairs
    .replace(/[*_~]{2,}/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/** Words per sentence below which a boundary is not worth a separate utterance ("1." or "Hi."). */
const MIN_WORDS = 2;
/** A run without punctuation longer than this is cut at a clause break so speech still starts. */
const MAX_CHUNK = 220;

const ABBREVIATIONS = new Set(["e.g", "i.e", "vs", "etc", "dr", "mr", "mrs", "ms", "inc", "ltd", "st", "approx"]);

function wordCount(text: string): number {
  return text.split(/\s+/).filter((word) => /[\p{L}\p{N}]/u.test(word)).length;
}

/**
 * Finds the end of the first complete sentence in `buffer` (exclusive index), or -1.
 * A sentence ends at . ! ? (with trailing citation markers, quotes or brackets) followed by
 * whitespace, or at a line break. A terminator at the very end of the buffer is not a
 * boundary yet: "3." may still become "3.5".
 */
function findBoundary(buffer: string, from: number): number {
  const pattern = /[.!?]+(?:\s*\[\d+(?:\s*[,-]\s*\d+)*\])*["')\]]*(?=\s)|\n/g;
  pattern.lastIndex = from;
  for (let match = pattern.exec(buffer); match; match = pattern.exec(buffer)) {
    const end = match.index + match[0].length;
    if (match[0] === "\n") {
      return end;
    }
    const before = buffer.slice(0, match.index + 1).split(/\s+/).at(-1)?.toLowerCase().replace(/^["'(\[]+/, "") ?? "";
    if (ABBREVIATIONS.has(before.replace(/\.$/, ""))) {
      continue;
    }
    return end;
  }
  return -1;
}

/** Cuts a long unpunctuated run at its last clause break, or at a space. */
function findClauseCut(buffer: string): number {
  if (buffer.length < MAX_CHUNK) {
    return -1;
  }
  const window = buffer.slice(0, MAX_CHUNK);
  const clause = Math.max(window.lastIndexOf(", "), window.lastIndexOf("; "), window.lastIndexOf(": "));
  if (clause > 40) {
    return clause + 1;
  }
  const space = window.lastIndexOf(" ");
  return space > 0 ? space : -1;
}

/**
 * Accumulates streamed text and hands back complete sentences (raw, markdown intact).
 * `push` returns the sentences that became complete, `flush` the remainder at stream end.
 */
export class SentenceChunker {
  private buffer = "";

  push(delta: string): string[] {
    this.buffer += delta;
    const out: string[] = [];
    let from = 0;
    for (;;) {
      let end = findBoundary(this.buffer, from);
      if (end < 0) {
        end = findClauseCut(this.buffer);
        if (end < 0) {
          break;
        }
      }
      const sentence = this.buffer.slice(0, end);
      if (wordCount(stripForSpeech(sentence)) < MIN_WORDS) {
        // Too short to speak alone ("1." or "Hi."): keep it and look for the next boundary.
        if (end >= this.buffer.length) {
          break;
        }
        from = end;
        continue;
      }
      out.push(sentence);
      this.buffer = this.buffer.slice(end);
      from = 0;
    }
    return out;
  }

  flush(): string[] {
    const rest = this.buffer;
    this.buffer = "";
    return rest.trim() === "" ? [] : [rest];
  }

  reset(): void {
    this.buffer = "";
  }

  /** Text received but not yet handed out. */
  get pending(): string {
    return this.buffer;
  }
}
