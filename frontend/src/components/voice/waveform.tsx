"use client";

import { useEffect, useRef } from "react";

import { useMediaQuery } from "@/lib/use-media-query";

export type WaveformMode = "listening" | "thinking" | "speaking" | "idle";

export interface WaveformProps {
  mode: WaveformMode;
  /** The microphone analyser. Read on every frame while listening. */
  getAnalyser: () => AnalyserNode | null;
  className?: string;
}

const BARS = 40;
const GAP = 3;
const MIN_BAR = 3;

/** Reads a design token (a CSS variable) so the canvas follows the theme. */
function token(element: Element, name: string): string {
  return getComputedStyle(element).getPropertyValue(name).trim();
}

/**
 * The voice waveform. Listening shows the live microphone spectrum as bars from the middle.
 * Speaking shows a travelling wave of rounded bars in the success colour, so the two states
 * look different without reading the label. Thinking is a slow sweep. With reduced motion the
 * canvas redraws a few times a second and the synthetic animations hold still.
 */
export function Waveform({ mode, getAnalyser, className }: WaveformProps) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const reducedMotion = useMediaQuery("(prefers-reduced-motion: reduce)");

  useEffect(() => {
    const element = canvas.current;
    const context = element?.getContext("2d");
    if (!element || !context) {
      return;
    }
    const data = new Uint8Array(128);
    let frame = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let phase = 0;

    const draw = () => {
      const ratio = window.devicePixelRatio || 1;
      const width = element.clientWidth;
      const height = element.clientHeight;
      if (element.width !== Math.round(width * ratio) || element.height !== Math.round(height * ratio)) {
        element.width = Math.round(width * ratio);
        element.height = Math.round(height * ratio);
      }
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.clearRect(0, 0, width, height);
      const analyser = mode === "listening" ? getAnalyser() : null;
      analyser?.getByteFrequencyData(data);
      if (!reducedMotion) {
        phase += mode === "thinking" ? 0.04 : 0.09;
      }
      const barWidth = Math.max(2, (width - GAP * (BARS - 1)) / BARS);
      context.fillStyle = token(
        element,
        mode === "speaking" ? "--success" : mode === "listening" ? "--accent" : "--line-strong",
      );
      for (let index = 0; index < BARS; index += 1) {
        let level = 0.08;
        if (mode === "listening" && analyser) {
          level = Math.max(0.08, (data[2 + Math.floor((index / BARS) * 40)] ?? 0) / 255);
        } else if (mode === "speaking") {
          level = reducedMotion
            ? 0.45
            : 0.3 + 0.55 * Math.abs(Math.sin(phase + index * 0.3)) * (0.65 + 0.35 * Math.sin(phase * 0.6 + index));
        } else if (mode === "thinking" && !reducedMotion) {
          const distance = Math.abs(index / BARS - (phase % 2) / 2);
          level = 0.1 + Math.max(0, 0.5 - distance * 3);
        }
        const barHeight = Math.max(MIN_BAR, level * height);
        context.beginPath();
        context.roundRect(index * (barWidth + GAP), (height - barHeight) / 2, barWidth, barHeight, Math.min(2, barWidth / 2));
        context.fill();
      }
    };

    const loop = () => {
      draw();
      if (reducedMotion) {
        // Listening still shows the real level, a few times a second.
        timer = setTimeout(loop, 250);
      } else {
        frame = requestAnimationFrame(loop);
      }
    };
    loop();
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(timer);
    };
  }, [mode, getAnalyser, reducedMotion]);

  return <canvas ref={canvas} aria-hidden className={className} />;
}
