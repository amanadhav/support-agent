import { describe, expect, it } from "vitest";

import {
  INITIAL_VOICE_MODEL,
  isActive,
  voiceReducer,
  type VoiceError,
  type VoiceEvent,
  type VoiceModel,
} from "./machine";

const NO_SPEECH: VoiceError = { code: "no-speech", message: "No speech detected.", fatal: false };
const DENIED: VoiceError = { code: "permission-denied", message: "Blocked.", fatal: true };

function run(events: VoiceEvent[], from: VoiceModel = INITIAL_VOICE_MODEL): VoiceModel {
  return events.reduce(voiceReducer, from);
}

describe("voice state machine", () => {
  it("walks the happy path", () => {
    const states: string[] = [];
    let model = INITIAL_VOICE_MODEL;
    for (const event of [
      { type: "enabled" },
      { type: "interim", text: "where is" },
      { type: "final", text: "where is my refund" },
      { type: "speaking" },
      { type: "turn.done" },
    ] satisfies VoiceEvent[]) {
      model = voiceReducer(model, event);
      states.push(model.state);
    }
    expect(states).toEqual(["listening", "listening", "thinking", "speaking", "listening"]);
    expect(model.final).toBe("where is my refund");
  });

  it("shows interim text until the final text replaces it", () => {
    const interim = run([{ type: "enabled" }, { type: "interim", text: "hello" }]);
    expect(interim.interim).toBe("hello");
    const final = voiceReducer(interim, { type: "final", text: "hello there" });
    expect(final).toMatchObject({ interim: "", final: "hello there", state: "thinking" });
  });

  it("ignores speech events while voice is off", () => {
    expect(run([{ type: "interim", text: "x" }, { type: "final", text: "x" }])).toBe(INITIAL_VOICE_MODEL);
  });

  it("returns to listening on interruption and keeps the new utterance", () => {
    const speaking = run([{ type: "enabled" }, { type: "final", text: "a" }, { type: "speaking" }]);
    const barged = run([{ type: "interrupted" }, { type: "interim", text: "actually wait" }], speaking);
    expect(barged).toMatchObject({ state: "listening", interim: "actually wait" });
  });

  it("only moves to speaking from thinking", () => {
    const listening = run([{ type: "enabled" }]);
    expect(voiceReducer(listening, { type: "speaking" })).toBe(listening);
    expect(voiceReducer(listening, { type: "turn.done" })).toBe(listening);
  });

  it("shows a recoverable error while listening and clears it on speech or recovery", () => {
    const failed = run([{ type: "enabled" }, { type: "failed", error: NO_SPEECH }]);
    expect(failed).toMatchObject({ state: "error", error: NO_SPEECH });
    expect(isActive(failed)).toBe(true);
    expect(voiceReducer(failed, { type: "interim", text: "hi" })).toMatchObject({ state: "listening", error: null });
    expect(voiceReducer(failed, { type: "recovered" })).toMatchObject({ state: "listening", error: null });
  });

  it("does not let a routine error interrupt thinking or speaking", () => {
    const thinking = run([{ type: "enabled" }, { type: "final", text: "a" }]);
    expect(voiceReducer(thinking, { type: "failed", error: NO_SPEECH })).toBe(thinking);
  });

  it("turns voice off on a fatal error and can be enabled again", () => {
    const denied = run([{ type: "enabled" }, { type: "failed", error: DENIED }]);
    expect(denied).toMatchObject({ state: "error", error: DENIED });
    expect(isActive(denied)).toBe(false);
    expect(voiceReducer(denied, { type: "recovered" })).toBe(denied);
    expect(voiceReducer(denied, { type: "enabled" })).toMatchObject({ state: "listening", error: null });
  });

  it("goes back to idle when disabled, from any state", () => {
    const speaking = run([{ type: "enabled" }, { type: "final", text: "a" }, { type: "speaking" }]);
    expect(voiceReducer(speaking, { type: "disabled" })).toEqual(INITIAL_VOICE_MODEL);
  });

  it("is terminal once unsupported", () => {
    const unsupported = run([{ type: "unsupported", reason: "No recogniser." }]);
    expect(unsupported).toMatchObject({ state: "unsupported", unsupportedReason: "No recogniser." });
    expect(run([{ type: "enabled" }, { type: "final", text: "a" }], unsupported)).toBe(unsupported);
  });
});
