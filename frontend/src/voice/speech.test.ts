import { describe, expect, it } from "vitest";

import { isEcho, tokenize } from "./echo-guard";
import { SentenceChunker, stripForSpeech } from "./speech-text";
import { SpokenTracker } from "./spoken-tracker";

describe("stripForSpeech", () => {
  it("removes citation markers, alone and grouped", () => {
    expect(stripForSpeech("Refunds take five days [1]. See also [2, 3] and [4][5].")).toBe(
      "Refunds take five days. See also and.",
    );
  });

  it("removes markdown syntax but keeps the words", () => {
    const markdown = "## Plans\n\n- **Pro** costs `$20` a month\n- _Team_ is [here](https://example.com/x)\n> quoted";
    expect(stripForSpeech(markdown)).toBe("Plans Pro costs $20 a month Team is here quoted");
  });

  it("drops code fences, images, and table pipes", () => {
    expect(stripForSpeech("Run this:\n```sh\nrm -rf x\n```\nDone.")).toBe("Run this: Done.");
    expect(stripForSpeech("Look ![chart](a.png) here")).toBe("Look here");
    expect(stripForSpeech("| a | b |\n| - | - |")).toBe("a b - -");
  });

  it("drops an unterminated code fence instead of reading it", () => {
    expect(stripForSpeech("Try this ```python\nprint(1)")).toBe("Try this");
  });

  it("numbers lists without reading the markers", () => {
    expect(stripForSpeech("1. Open settings\n2. Click billing")).toBe("Open settings Click billing");
  });

  it("leaves plain prose alone", () => {
    expect(stripForSpeech("Your plan renews on March 3rd.")).toBe("Your plan renews on March 3rd.");
  });
});

describe("SentenceChunker", () => {
  it("emits a sentence as soon as it is complete, across token boundaries", () => {
    const chunker = new SentenceChunker();
    expect(chunker.push("Your refund")).toEqual([]);
    expect(chunker.push(" is approved.")).toEqual([]); // the period may still be part of a number
    expect(chunker.push(" It arrives")).toEqual(["Your refund is approved."]);
    expect(chunker.push(" in five days! Anything")).toEqual([" It arrives in five days!"]);
    expect(chunker.flush()).toEqual([" Anything"]);
  });

  it("does not split decimals or abbreviations", () => {
    const chunker = new SentenceChunker();
    expect(chunker.push("The fee is 3.5 percent, e.g. for Pro. Next one ")).toEqual([
      "The fee is 3.5 percent, e.g. for Pro.",
    ]);
  });

  it("keeps a citation marker with the sentence it follows", () => {
    const chunker = new SentenceChunker();
    expect(chunker.push("Refunds take five days. [1] It is fast. ")).toEqual([
      "Refunds take five days. [1]",
      " It is fast.",
    ]);
  });

  it("merges a fragment too short to speak into the next sentence", () => {
    const chunker = new SentenceChunker();
    expect(chunker.push("1. Open the billing page. Then click save. ")).toEqual([
      "1. Open the billing page.",
      " Then click save.",
    ]);
    const next = new SentenceChunker();
    expect(next.push("Hi. How can I help you today? ")).toEqual(["Hi. How can I help you today?"]);
  });

  it("splits on line breaks so list items and headings are not held back", () => {
    const chunker = new SentenceChunker();
    expect(chunker.push("Your options\nPay by card\nPay by invoice\n")).toEqual([
      "Your options\n",
      "Pay by card\n",
      "Pay by invoice\n",
    ]);
  });

  it("cuts a long run without punctuation so speech still starts", () => {
    const chunker = new SentenceChunker();
    const long = `${"alpha beta gamma delta, ".repeat(12)}tail`;
    const out = chunker.push(long);
    expect(out.length).toBeGreaterThan(0);
    expect(out[0]?.length).toBeLessThanOrEqual(220);
    expect(out.join("") + chunker.flush().join("")).toBe(long);
  });

  it("flush returns nothing for whitespace and reset forgets the buffer", () => {
    const chunker = new SentenceChunker();
    chunker.push("   ");
    expect(chunker.flush()).toEqual([]);
    chunker.push("half a sentence");
    chunker.reset();
    expect(chunker.pending).toBe("");
    expect(chunker.flush()).toEqual([]);
  });
});

describe("isEcho", () => {
  const spoken = "Your refund of forty dollars has been approved and will arrive in five days.";

  it("treats a recognised repeat of the spoken words as echo", () => {
    expect(isEcho("your refund of forty dollars has been approved", spoken)).toBe(true);
  });

  it("tolerates a garbled echo", () => {
    expect(isEcho("refund of forty dollars has approved and will arrive", spoken)).toBe(true);
  });

  it("lets real speech through even when it shares common words", () => {
    expect(isEcho("wait what about the refund for my other order", spoken)).toBe(false);
    expect(isEcho("no stop that is wrong", spoken)).toBe(false);
  });

  it("handles single words", () => {
    expect(isEcho("stop", spoken)).toBe(false);
    expect(isEcho("refund", spoken)).toBe(true);
  });

  it("catches a blend of two spoken answers and garbled words", () => {
    const record =
      "I can't see your account email until you verify it. " +
      "I don't have enough information to identify which email is on your account.";
    const blended =
      "I can't see your account email until you I don't have enough information to identify which email is on your account";
    expect(isEcho(blended, record)).toBe(true);
    expect(isEcho("i cant see you account emails until you", record)).toBe(true);
    expect(isEcho("what about my account email", record)).toBe(false);
  });

  it("ignores empty text and never calls anything echo with nothing spoken", () => {
    expect(isEcho("   ", spoken)).toBe(true);
    expect(isEcho("hello there", "")).toBe(false);
  });

  it("normalises case, punctuation, and apostrophes", () => {
    expect(tokenize("Don't STOP, me!")).toEqual(["dont", "stop", "me"]);
  });
});

describe("SpokenTracker", () => {
  it("reports finished sentences in order", () => {
    const tracker = new SpokenTracker();
    const a = tracker.enqueue("First sentence.");
    const b = tracker.enqueue("Second sentence.");
    tracker.start(a);
    tracker.finish(a);
    expect(tracker.heardText()).toBe("First sentence.");
    tracker.start(b);
    tracker.finish(b);
    expect(tracker.heardText()).toBe("First sentence. Second sentence.");
    expect(tracker.busy).toBe(false);
  });

  it("counts only the words the synthesiser reached in the current sentence", () => {
    const tracker = new SpokenTracker();
    const a = tracker.enqueue("One two three four.");
    tracker.start(a);
    tracker.boundary(a, 8); // about to say "three"
    expect(tracker.heardText()).toBe("One two");
    expect(tracker.busy).toBe(true);
  });

  it("does not count queued sentences as heard", () => {
    const tracker = new SpokenTracker();
    const a = tracker.enqueue("Spoken already.");
    tracker.enqueue("Still waiting.");
    tracker.start(a);
    tracker.finish(a);
    expect(tracker.heardText()).toBe("Spoken already.");
    expect(tracker.echoReference()).toContain("Still waiting.");
  });

  it("keeps what was heard when pending speech is cancelled", () => {
    const tracker = new SpokenTracker();
    const a = tracker.enqueue("Done one.");
    const b = tracker.enqueue("Half way through now.");
    tracker.enqueue("Never spoken.");
    tracker.start(a);
    tracker.finish(a);
    tracker.start(b);
    tracker.boundary(b, 9); // reached "through"
    tracker.cancelPending();
    expect(tracker.heardText()).toBe("Done one. Half way");
    expect(tracker.busy).toBe(false);
    expect(tracker.has(b)).toBe(true);
  });

  it("clear forgets everything", () => {
    const tracker = new SpokenTracker();
    const a = tracker.enqueue("Gone.");
    tracker.finish(a);
    tracker.clear();
    expect(tracker.heardText()).toBe("");
    expect(tracker.has(a)).toBe(false);
  });
});
