"use client";

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";

import { useChatStoreApi } from "@/components/chat/store-context";

import { VoiceController } from "./controller";
import { browserEnvironment, type VoiceEnvironment } from "./environment";
import { INITIAL_VOICE_MODEL, isActive, type VoiceModel } from "./machine";

export interface Voice {
  model: VoiceModel;
  /** Voice mode is on: the microphone is open. */
  on: boolean;
  toggle(): void;
  /** Stop the reply, spoken or streaming, and keep listening. */
  stop(): void;
  getAnalyser(): AnalyserNode | null;
}

const NO_SUBSCRIBE = () => () => undefined;
const initialModel = () => INITIAL_VOICE_MODEL;

/**
 * Voice mode for the chat: speech to text in, text to speech out, over the same store (and
 * so the same session and transcript) as typed messages. `environment` is injectable for tests.
 */
export function useVoice(environment?: VoiceEnvironment): Voice {
  const store = useChatStoreApi();
  const [controller, setController] = useState<VoiceController | null>(null);

  useEffect(() => {
    const created = new VoiceController(store, environment ?? browserEnvironment());
    // The controller needs `window`, so it exists only after mount. It is an external system
    // this effect connects to, which is what effects are for.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setController(created);
    return () => {
      created.dispose(); // releases the microphone and the audio context
      setController(null);
    };
  }, [store, environment]);

  useEffect(() => {
    if (controller === null) {
      return;
    }
    // Escape interrupts a reply that is being prepared or spoken, like the stop button.
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.defaultPrevented && controller.onKey(event.key)) {
        event.preventDefault();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [controller]);

  const model = useSyncExternalStore(
    controller?.subscribe ?? NO_SUBSCRIBE,
    controller?.getModel ?? initialModel,
    initialModel,
  );
  const getAnalyser = useCallback(() => controller?.getAnalyser() ?? null, [controller]);

  return useMemo(
    () => ({
      model,
      on: isActive(model),
      toggle: () => controller?.toggle(),
      stop: () => controller?.stop(),
      getAnalyser,
    }),
    [model, controller, getAnalyser],
  );
}
