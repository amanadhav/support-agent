import { describe, expect, it } from "vitest";

import { FIXTURES } from "@/contract/fixtures.generated";

import { readEventStream, SseByteDecoder, SseParser, type SseMessage } from "./sse";

function parseText(...chunks: string[]): SseMessage[] {
  const messages: SseMessage[] = [];
  const parser = new SseParser((message) => messages.push(message));
  for (const chunk of chunks) {
    parser.feed(chunk);
  }
  parser.end();
  return messages;
}

function parseBytes(chunks: Uint8Array[]): SseMessage[] {
  const messages: SseMessage[] = [];
  const decoder = new SseByteDecoder((message) => messages.push(message));
  for (const chunk of chunks) {
    decoder.push(chunk);
  }
  decoder.end();
  return messages;
}

/** Small deterministic generator so a failing split can be reproduced from its seed. */
function mulberry32(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function splitRandomly(bytes: Uint8Array, random: () => number, maxChunk: number): Uint8Array[] {
  const chunks: Uint8Array[] = [];
  let offset = 0;
  while (offset < bytes.length) {
    const size = 1 + Math.floor(random() * maxChunk);
    chunks.push(bytes.slice(offset, offset + size));
    offset += size;
  }
  return chunks;
}

// Non-ASCII samples are built from code points so this file stays plain ASCII.
const E_ACUTE = String.fromCodePoint(0xe9); // 2 bytes in UTF-8
const EURO = String.fromCodePoint(0x20ac); // 3 bytes
const ROCKET = String.fromCodePoint(0x1f680); // 4 bytes, a surrogate pair in UTF-16
const BOM = String.fromCodePoint(0xfeff);

describe("SseParser", () => {
  it("parses a frame with an event name and data", () => {
    expect(parseText('event: step\ndata: {"a":1}\n\n')).toEqual([
      { event: "step", data: '{"a":1}', id: null, retry: null },
    ]);
  });

  it("defaults the event name to message", () => {
    expect(parseText("data: hello\n\n")).toEqual([
      { event: "message", data: "hello", id: null, retry: null },
    ]);
  });

  it("joins multiple data lines with a line feed", () => {
    const [message] = parseText("data: first\ndata: second\ndata:\ndata: fourth\n\n");
    expect(message?.data).toBe("first\nsecond\n\nfourth");
  });

  it("strips exactly one leading space from a value", () => {
    const [message] = parseText("data:  two spaces\n\n");
    expect(message?.data).toBe(" two spaces");
  });

  it("accepts a value without a space after the colon", () => {
    const [message] = parseText("event:step\ndata:x\n\n");
    expect(message).toMatchObject({ event: "step", data: "x" });
  });

  it("keeps colons inside the value", () => {
    const [message] = parseText('data: {"url":"http://a:1/b"}\n\n');
    expect(message?.data).toBe('{"url":"http://a:1/b"}');
  });

  it("treats a line without a colon as a field with an empty value", () => {
    const [message] = parseText("data\ndata: x\n\n");
    expect(message?.data).toBe("\nx");
  });

  it("ignores comments, including keep-alive comments between frames", () => {
    const messages = parseText(": keep-alive\n\n:another\ndata: 1\n: inside a frame\n\n: tail\n");
    expect(messages.map((message) => message.data)).toEqual(["1"]);
  });

  it("does not dispatch a frame that has no data", () => {
    expect(parseText("event: heartbeat\n\n\n\ndata: real\n\n")).toEqual([
      { event: "message", data: "real", id: null, retry: null },
    ]);
  });

  it("resets the event name after each frame", () => {
    const messages = parseText("event: a\ndata: 1\n\ndata: 2\n\n");
    expect(messages.map((message) => message.event)).toEqual(["a", "message"]);
  });

  it("keeps the last event id across frames and ignores ids containing NUL", () => {
    const messages = parseText(
      `id: 7\ndata: 1\n\ndata: 2\n\nid: bad${String.fromCharCode(0)}id\ndata: 3\n\nid:\ndata: 4\n\n`,
    );
    expect(messages.map((message) => message.id)).toEqual(["7", "7", "7", ""]);
  });

  it("reports retry only for frames that carry a valid one", () => {
    const messages = parseText("retry: 1500\ndata: 1\n\nretry: soon\ndata: 2\n\ndata: 3\n\n");
    expect(messages.map((message) => message.retry)).toEqual([1500, null, null]);
  });

  it("ignores unknown fields", () => {
    expect(parseText("foo: bar\ndata: 1\n\n")).toHaveLength(1);
  });

  it.each([
    ["LF", "\n"],
    ["CRLF", "\r\n"],
    ["CR", "\r"],
  ])("accepts %s line endings", (_name, eol) => {
    const messages = parseText(
      ["event: a", "data: 1", "data: 2", "", "data: 3", "", ""].join(eol),
    );
    expect(messages).toEqual([
      { event: "a", data: "1\n2", id: null, retry: null },
      { event: "message", data: "3", id: null, retry: null },
    ]);
  });

  it("accepts mixed line endings in one stream", () => {
    const messages = parseText("data: 1\r\n\r\ndata: 2\r\rdata: 3\n\n");
    expect(messages.map((message) => message.data)).toEqual(["1", "2", "3"]);
  });

  it("treats CR at the end of a chunk and LF at the start of the next as one line ending", () => {
    const messages = parseText("data: 1\r", "\n\r", "\ndata: 2\r\n", "\r\n");
    expect(messages.map((message) => message.data)).toEqual(["1", "2"]);
  });

  it("does not swallow a LF that is its own line ending after a completed CR", () => {
    // "data: 1" CR, then CR LF: the second chunk starts with CR, not LF.
    const messages = parseText("data: 1\r", "\r\ndata: 2\n\n");
    expect(messages.map((message) => message.data)).toEqual(["1", "2"]);
  });

  it("dispatches as soon as the blank line is complete, without waiting for more input", () => {
    const messages: SseMessage[] = [];
    const parser = new SseParser((message) => messages.push(message));
    parser.feed("data: now\n");
    expect(messages).toHaveLength(0);
    parser.feed("\r");
    expect(messages).toHaveLength(1);
  });

  it("strips a leading byte order mark only at the start of the stream", () => {
    const messages = parseText(`${BOM}data: 1\n\n`, `data: ${BOM}2\n\n`);
    expect(messages.map((message) => message.data)).toEqual(["1", `${BOM}2`]);
  });

  it("handles a field name split across chunks", () => {
    const messages = parseText("da", "ta", ": hel", "lo\n", "\n");
    expect(messages.map((message) => message.data)).toEqual(["hello"]);
  });

  it("discards an unterminated frame at the end of the stream", () => {
    expect(parseText("data: done\n\ndata: cut off mid-fra")).toEqual([
      { event: "message", data: "done", id: null, retry: null },
    ]);
    expect(parseText("data: complete line but no blank line\n")).toEqual([]);
  });

  it("ignores empty chunks", () => {
    expect(parseText("", "data: 1", "", "\n\n", "")).toHaveLength(1);
  });
});

describe("SseByteDecoder", () => {
  const encoder = new TextEncoder();

  it("keeps multi-byte characters intact when a chunk boundary splits them", () => {
    const text = `data: caf${E_ACUTE} ${EURO}5 ${ROCKET} done\n\n`;
    const bytes = encoder.encode(text);
    for (let cut = 1; cut < bytes.length; cut += 1) {
      const messages = parseBytes([bytes.slice(0, cut), bytes.slice(cut)]);
      expect(messages, `split at byte ${cut}`).toEqual([
        { event: "message", data: `caf${E_ACUTE} ${EURO}5 ${ROCKET} done`, id: null, retry: null },
      ]);
    }
  });

  it("parses a stream delivered one byte at a time", () => {
    const text = `event: note\r\ndata: ${ROCKET}${E_ACUTE}\r\ndata: line 2\r\n\r\n: ping\r\n\r\ndata: 3\n\n`;
    const bytes = encoder.encode(text);
    const messages = parseBytes([...bytes].map((byte) => Uint8Array.of(byte)));
    expect(messages).toEqual([
      { event: "note", data: `${ROCKET}${E_ACUTE}\nline 2`, id: null, retry: null },
      { event: "message", data: "3", id: null, retry: null },
    ]);
  });

  it("strips a UTF-8 byte order mark", () => {
    const bytes = new Uint8Array([0xef, 0xbb, 0xbf, ...encoder.encode("data: 1\n\n")]);
    expect(parseBytes([bytes.slice(0, 2), bytes.slice(2)])[0]?.data).toBe("1");
  });

  it("produces the same messages for any chunking of a realistic stream", () => {
    // Every fixture event, framed the way the server frames them, with the line ending
    // rotating between LF, CRLF, and CR, a heartbeat comment after every fifth frame, and
    // some non-ASCII text mixed in.
    const eols = ["\n", "\r\n", "\r"];
    let index = 0;
    let wire = "";
    const expected: SseMessage[] = [];
    for (const events of Object.values(FIXTURES)) {
      for (const event of events) {
        const eol = eols[index % eols.length] ?? "\n";
        const data = JSON.stringify({ ...event, note: `${E_ACUTE}${EURO}${ROCKET} #${index}` });
        wire += `event: ${event.type}${eol}data: ${data}${eol}${eol}`;
        if (index % 5 === 4) {
          wire += `: heartbeat${eol}${eol}`;
        }
        expected.push({ event: event.type, data, id: null, retry: null });
        index += 1;
      }
    }
    const bytes = encoder.encode(wire);
    expect(parseBytes([bytes])).toEqual(expected);

    for (let seed = 1; seed <= 150; seed += 1) {
      const random = mulberry32(seed);
      // Mostly tiny chunks, sometimes large ones, so boundaries land everywhere.
      const maxChunk = seed % 3 === 0 ? 4096 : seed % 3 === 1 ? 7 : 64;
      const chunks = splitRandomly(bytes, random, maxChunk);
      const actual = parseBytes(chunks);
      if (actual.length !== expected.length) {
        throw new Error(`seed ${seed}: expected ${expected.length} messages, got ${actual.length}`);
      }
      actual.forEach((message, position) => {
        expect(message, `seed ${seed}, message ${position}`).toEqual(expected[position]);
      });
    }
  });
});

describe("readEventStream", () => {
  const encoder = new TextEncoder();

  function streamOf(chunks: Uint8Array[], failWith?: Error): ReadableStream<Uint8Array> {
    let index = 0;
    return new ReadableStream<Uint8Array>({
      pull(controller) {
        const chunk = chunks[index];
        index += 1;
        if (chunk) {
          controller.enqueue(chunk);
        } else if (failWith) {
          controller.error(failWith);
        } else {
          controller.close();
        }
      },
    });
  }

  it("delivers messages in order and reports activity per chunk", async () => {
    const messages: string[] = [];
    let activity = 0;
    const body = streamOf([encoder.encode("data: 1\n\nda"), encoder.encode("ta: 2\n\n")]);
    await readEventStream(body, (message) => messages.push(message.data), {
      onActivity: () => {
        activity += 1;
      },
    });
    expect(messages).toEqual(["1", "2"]);
    expect(activity).toBe(2);
    expect(body.locked).toBe(false);
  });

  it("rejects with the stream error after delivering what arrived, and releases the lock", async () => {
    const messages: string[] = [];
    const failure = new Error("connection reset");
    const body = streamOf([encoder.encode("data: 1\n\ndata: partial")], failure);
    await expect(
      readEventStream(body, (message) => messages.push(message.data)),
    ).rejects.toBe(failure);
    expect(messages).toEqual(["1"]);
    expect(body.locked).toBe(false);
  });
});
