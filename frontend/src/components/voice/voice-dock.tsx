"use client";

import { Mic, MicOff, Square, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import type { VoiceEnvironment } from "@/voice/environment";
import type { VoiceModel, VoiceState } from "@/voice/machine";
import { useVoice, type Voice } from "@/voice/use-voice";

import { Waveform, type WaveformMode } from "./waveform";

const LABELS: Partial<Record<VoiceState, string>> = {
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
};

const MODES: Record<VoiceState, WaveformMode> = {
  idle: "idle",
  listening: "listening",
  thinking: "thinking",
  speaking: "speaking",
  error: "listening",
  unsupported: "idle",
};

/** What a screen reader hears when the state changes. */
export function announcement(model: VoiceModel): string {
  if (model.error) {
    return model.error.message;
  }
  if (model.state === "unsupported") {
    return model.unsupportedReason ?? "";
  }
  return LABELS[model.state] ?? "Voice mode off";
}

export function VoiceToggle({ voice }: { voice: Voice }) {
  const { model, on } = voice;
  const unsupported = model.state === "unsupported";
  const label = unsupported
    ? "Voice mode is not available in this browser"
    : on
      ? "Turn voice mode off"
      : "Turn voice mode on";
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={label}
      aria-pressed={on}
      disabled={unsupported}
      title={label}
      onClick={voice.toggle}
      className={cn(on && "text-accent-text")}
    >
      {unsupported ? <MicOff aria-hidden /> : <Mic aria-hidden />}
    </Button>
  );
}

/** The panel above the message box: waveform, state, live transcript, stop. */
export function VoiceDock({ voice }: { voice: Voice }) {
  const { model, on } = voice;
  const unsupported = model.state === "unsupported";
  const busy = model.state === "thinking" || model.state === "speaking";
  const transcript = model.interim || model.final;

  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {announcement(model)}
      </p>
      {unsupported ? (
        <p
          className="flex items-start gap-2 border-b border-line px-3 py-2 text-xs text-fg-muted"
          data-testid="voice-unsupported"
        >
          <MicOff aria-hidden className="mt-0.5 size-3.5 shrink-0" />
          {model.unsupportedReason}
        </p>
      ) : null}
      {model.error ? (
        <p
          role="alert"
          className="flex items-start gap-2 border-b border-line bg-danger-soft px-3 py-2 text-xs text-fg"
          data-testid="voice-error"
        >
          <TriangleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0 text-danger" />
          {model.error.message}
        </p>
      ) : null}
      {on ? (
        <section
          aria-label="Voice mode"
          className="animate-enter border-b border-line px-3 py-2.5"
          data-testid="voice-dock"
          data-state={model.state}
        >
          <div className="flex items-center gap-3">
            <Waveform mode={MODES[model.state]} getAnalyser={voice.getAnalyser} className="h-10 min-w-0 flex-1" />
            <span className="w-20 shrink-0 text-right text-xs font-medium text-fg-muted" data-testid="voice-state">
              {LABELS[model.state] ?? "Listening"}
            </span>
            <Button variant="secondary" size="icon" aria-label="Interrupt reply" disabled={!busy} onClick={voice.stop}>
              <Square aria-hidden className="fill-current" />
            </Button>
          </div>
          <p
            aria-label="Live transcript"
            data-testid="voice-transcript"
            className={cn("mt-1.5 min-h-5 text-sm [overflow-wrap:anywhere]", model.interim ? "text-fg-subtle" : "text-fg")}
          >
            {transcript || <span className="text-fg-subtle">Speak any time. Talk over a reply to interrupt it.</span>}
          </p>
        </section>
      ) : null}
    </>
  );
}

export interface VoiceModeProps {
  /** Browser APIs to use instead of the real ones (tests). */
  environment?: VoiceEnvironment;
  /** Receives the toggle and the dock to place in the composer, and the voice handle. */
  children: (parts: { toggle: ReactNode; dock: ReactNode; voice: Voice }) => ReactNode;
}

/** Owns voice mode for the console and hands its pieces to the composer. */
export function VoiceMode({ children, environment }: VoiceModeProps) {
  const voice = useVoice(environment);
  return children({ toggle: <VoiceToggle voice={voice} />, dock: <VoiceDock voice={voice} />, voice });
}
