"use client";

import { ArrowUp, Square } from "lucide-react";
import { useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import { formatCount } from "@/lib/format";
import { MAX_MESSAGE_LENGTH } from "@/state/store";

/** The counter appears once the draft is within this many characters of the limit. */
export const COUNTER_THRESHOLD = 400;
const MAX_HEIGHT_PX = 200;

export interface ComposerProps {
  busy: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  /**
   * Where the voice toggle mounts. Rendered inside the composer, left of the send control,
   * so the voice channel can plug in without touching this component.
   */
  voiceSlot?: ReactNode;
  /** The voice panel: shown above the message box while voice mode is on. */
  voiceDock?: ReactNode;
}

/** The message box. Enter sends, Shift+Enter adds a line, and a stop button replaces send mid-reply. */
export function Composer({ busy, onSend, onStop, voiceSlot, voiceDock }: ComposerProps) {
  const [draft, setDraft] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const element = field.current;
    if (element) {
      element.style.height = "auto";
      element.style.height = `${Math.min(element.scrollHeight, MAX_HEIGHT_PX)}px`;
    }
  }, [draft]);

  const remaining = MAX_MESSAGE_LENGTH - draft.length;
  const tooLong = remaining < 0;
  const canSend = !busy && draft.trim() !== "" && !tooLong;

  const submit = () => {
    if (!canSend) {
      return;
    }
    onSend(draft);
    setDraft("");
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };

  return (
    <form
      aria-label="Message composer"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
      className="mx-auto w-full max-w-3xl px-4 pb-4 sm:px-6"
    >
      <div className="rounded-2xl border border-line-strong bg-surface shadow-pop focus-within:border-accent">
        {voiceDock}
        <label htmlFor="message" className="sr-only">
          Message
        </label>
        <textarea
          id="message"
          ref={field}
          rows={1}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Ask about plans, billing, or your account"
          aria-describedby="composer-hint"
          className="block max-h-[200px] w-full resize-none bg-transparent px-4 pt-3 pb-1 text-md text-fg outline-none placeholder:text-fg-subtle"
        />
        <div className="flex items-center gap-2 px-2 pb-2">
          <div data-slot="voice-toggle" className="flex items-center">
            {voiceSlot}
          </div>
          <p id="composer-hint" className="min-w-0 flex-1 truncate px-1 text-2xs text-fg-subtle">
            Enter to send, Shift+Enter for a new line
          </p>
          {remaining <= COUNTER_THRESHOLD ? (
            <span
              data-testid="char-counter"
              className={cn("text-2xs tabular", tooLong ? "font-medium text-danger" : "text-fg-subtle")}
              role={tooLong ? "alert" : undefined}
            >
              {tooLong
                ? `${formatCount(-remaining)} over the limit`
                : `${formatCount(remaining)} left`}
            </span>
          ) : null}
          {busy ? (
            <Button variant="secondary" size="icon" aria-label="Stop reply" onClick={onStop}>
              <Square aria-hidden className="fill-current" />
            </Button>
          ) : (
            <Button variant="primary" size="icon" type="submit" aria-label="Send message" disabled={!canSend}>
              <ArrowUp aria-hidden />
            </Button>
          )}
        </div>
      </div>
    </form>
  );
}
