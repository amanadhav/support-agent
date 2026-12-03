"use client";

import { Check, Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "./button";

const FEEDBACK_MS = 1600;

const TEXT = { idle: "Copy", copied: "Copied", failed: "Copy failed" } as const;

export interface CopyButtonProps {
  /** The text to copy. */
  value: string;
  /** What is being copied, completing the accessible name: "Copy system prompt". */
  subject: string;
  className?: string;
}

/** Copies text to the clipboard and confirms it, visibly and to assistive technology. */
export function CopyButton({ value, subject, className }: CopyButtonProps) {
  const [state, setState] = useState<keyof typeof TEXT>("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timer.current), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      // Clipboard access can be denied (permissions, insecure context). Say so instead of
      // pretending it worked.
      setState("failed");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState("idle"), FEEDBACK_MS);
  };

  return (
    <Button variant="ghost" size="sm" className={className} onClick={() => void copy()}>
      {state === "copied" ? <Check aria-hidden /> : <Copy aria-hidden />}
      <span aria-live="polite">{TEXT[state]}</span>
      <span className="sr-only">{subject}</span>
    </Button>
  );
}
