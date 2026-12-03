/**
 * The voice mode state machine, as a pure reducer. The hook feeds it events from the
 * recogniser, the speaker, and the transport, and renders whatever state comes back.
 *
 *   idle -> listening -> thinking -> speaking -> listening ...
 *   any state -> error (recoverable errors return to listening, fatal ones turn voice off)
 *   unsupported is terminal
 */

export type VoiceState = "idle" | "listening" | "thinking" | "speaking" | "error" | "unsupported";

export type VoiceErrorCode = "permission-denied" | "no-microphone" | "no-speech" | "network" | "recognition";

export interface VoiceError {
  code: VoiceErrorCode;
  message: string;
  /** Fatal errors turn voice mode off. The others keep listening and clear on their own. */
  fatal: boolean;
}

export interface VoiceModel {
  state: VoiceState;
  /** Text still being recognised. */
  interim: string;
  /** The last finished utterance. */
  final: string;
  error: VoiceError | null;
  /** Why voice is unavailable, when `state` is unsupported. */
  unsupportedReason: string | null;
}

export type VoiceEvent =
  | { type: "unsupported"; reason: string }
  /** The microphone and recogniser are up. */
  | { type: "enabled" }
  | { type: "disabled" }
  | { type: "interim"; text: string }
  | { type: "final"; text: string }
  /** The first sentence of the reply was queued for speech. */
  | { type: "speaking" }
  /** The reply is finished and spoken, or there was nothing to speak. */
  | { type: "turn.done" }
  /** Barge-in or the stop button. */
  | { type: "interrupted" }
  | { type: "failed"; error: VoiceError }
  | { type: "recovered" };

export const INITIAL_VOICE_MODEL: VoiceModel = {
  state: "idle",
  interim: "",
  final: "",
  error: null,
  unsupportedReason: null,
};

/** Whether voice mode is on: the microphone is open, whatever the machine is doing. */
export function isActive(model: VoiceModel): boolean {
  return (
    model.state === "listening" ||
    model.state === "thinking" ||
    model.state === "speaking" ||
    (model.state === "error" && model.error?.fatal === false)
  );
}

export function voiceReducer(model: VoiceModel, event: VoiceEvent): VoiceModel {
  if (model.state === "unsupported") {
    return model;
  }
  switch (event.type) {
    case "unsupported":
      return { ...INITIAL_VOICE_MODEL, state: "unsupported", unsupportedReason: event.reason };
    case "enabled":
      return model.state === "idle" || model.state === "error" ? { ...INITIAL_VOICE_MODEL, state: "listening" } : model;
    case "disabled":
      return model.state === "idle" ? model : { ...INITIAL_VOICE_MODEL };
    case "interim":
      if (!isActive(model)) {
        return model;
      }
      return {
        ...model,
        state: model.state === "error" ? "listening" : model.state,
        error: null,
        interim: event.text,
        final: event.text === "" ? model.final : "",
      };
    case "final":
      if (!isActive(model)) {
        return model;
      }
      return { ...model, state: "thinking", interim: "", final: event.text, error: null };
    case "speaking":
      return model.state === "thinking" ? { ...model, state: "speaking" } : model;
    case "turn.done":
    case "interrupted":
      return model.state === "thinking" || model.state === "speaking" ? { ...model, state: "listening" } : model;
    case "failed":
      if (event.error.fatal) {
        return { ...INITIAL_VOICE_MODEL, state: "error", error: event.error };
      }
      // A recoverable error only replaces the display while we are waiting for the customer.
      return model.state === "listening" || model.state === "error" ? { ...model, state: "error", error: event.error } : model;
    case "recovered":
      return model.state === "error" && model.error?.fatal === false ? { ...model, state: "listening", error: null } : model;
  }
}
