/**
 * Incremental server-sent-events parser.
 *
 * It follows the WHATWG event stream interpretation rules and is fed arbitrary slices of
 * the response, so it has to be correct when a chunk boundary falls anywhere: inside a
 * multi-byte UTF-8 sequence, between the CR and LF of one line ending, or mid field name.
 * `EventSource` is not used because the chat stream is a POST with a body.
 */

export interface SseMessage {
  /** Value of the `event` field, or "message" when the frame had none. */
  event: string;
  /** The `data` lines of the frame joined with a line feed. */
  data: string;
  /** Last `id` seen on the stream so far, per the specification it persists across frames. */
  id: string | null;
  /** Reconnection delay requested by the server on this frame, in milliseconds. */
  retry: number | null;
}

// Written as a code point: a literal byte order mark is invisible and easy to lose in an editor.
const BOM = String.fromCharCode(0xfeff);
const LINE_END = /\r\n|\r|\n/g;

export class SseParser {
  private buffer = "";
  private dataLines: string[] = [];
  private eventType = "";
  private lastEventId: string | null = null;
  private retry: number | null = null;
  private atStart = true;
  /** The previous chunk ended in CR, so a leading LF now belongs to that line ending. */
  private pendingLf = false;

  constructor(private readonly onMessage: (message: SseMessage) => void) {}

  /** Feed decoded text. Complete frames are dispatched synchronously, in order. */
  feed(chunk: string): void {
    if (chunk === "") {
      return;
    }
    let text = chunk;
    if (this.atStart) {
      this.atStart = false;
      if (text.startsWith(BOM)) {
        text = text.slice(1);
      }
    }
    if (this.pendingLf) {
      this.pendingLf = false;
      if (text.startsWith("\n")) {
        text = text.slice(1);
      }
    }
    this.buffer += text;

    let lineStart = 0;
    LINE_END.lastIndex = 0;
    for (let match = LINE_END.exec(this.buffer); match; match = LINE_END.exec(this.buffer)) {
      const isLoneCrAtEnd = match[0] === "\r" && match.index === this.buffer.length - 1;
      this.handleLine(this.buffer.slice(lineStart, match.index));
      lineStart = match.index + match[0].length;
      if (isLoneCrAtEnd) {
        // The line is complete either way. Only remember to swallow a LF that follows.
        this.pendingLf = true;
      }
    }
    this.buffer = this.buffer.slice(lineStart);
  }

  /**
   * End of stream. An unterminated frame is discarded, as the specification requires, so a
   * connection cut mid-event never produces a half-parsed message.
   */
  end(): void {
    this.buffer = "";
    this.dataLines = [];
    this.eventType = "";
    this.retry = null;
    this.pendingLf = false;
  }

  private handleLine(line: string): void {
    if (line === "") {
      this.dispatch();
      return;
    }
    if (line.startsWith(":")) {
      return; // comment, used by servers as a keep-alive
    }
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }
    switch (field) {
      case "event":
        this.eventType = value;
        break;
      case "data":
        this.dataLines.push(value);
        break;
      case "id":
        if (!value.includes("\u0000")) {
          this.lastEventId = value;
        }
        break;
      case "retry":
        if (/^\d+$/.test(value)) {
          this.retry = Number(value);
        }
        break;
      default:
        break; // unknown fields are ignored
    }
  }

  private dispatch(): void {
    const hasData = this.dataLines.length > 0;
    const message: SseMessage = {
      event: this.eventType || "message",
      data: this.dataLines.join("\n"),
      id: this.lastEventId,
      retry: this.retry,
    };
    this.dataLines = [];
    this.eventType = "";
    this.retry = null;
    if (hasData) {
      this.onMessage(message);
    }
  }
}

/**
 * Byte-level front end for the parser. A streaming TextDecoder keeps partial UTF-8
 * sequences across chunk boundaries instead of emitting replacement characters.
 */
export class SseByteDecoder {
  private readonly decoder = new TextDecoder("utf-8");
  private readonly parser: SseParser;

  constructor(onMessage: (message: SseMessage) => void) {
    this.parser = new SseParser(onMessage);
  }

  push(bytes: Uint8Array): void {
    this.parser.feed(this.decoder.decode(bytes, { stream: true }));
  }

  end(): void {
    this.parser.feed(this.decoder.decode());
    this.parser.end();
  }
}

export interface ReadEventStreamOptions {
  /** Called for every chunk received, before parsing. Used to reset idle watchdogs. */
  onActivity?: () => void;
}

/**
 * Drain a response body through the parser. Resolves when the stream ends, rejects when it
 * errors (including the AbortError raised when the request is aborted). The reader lock is
 * always released.
 */
export async function readEventStream(
  body: ReadableStream<Uint8Array>,
  onMessage: (message: SseMessage) => void,
  options: ReadEventStreamOptions = {},
): Promise<void> {
  const decoder = new SseByteDecoder(onMessage);
  const reader = body.getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      options.onActivity?.();
      decoder.push(value);
    }
    decoder.end();
  } finally {
    reader.releaseLock();
  }
}
