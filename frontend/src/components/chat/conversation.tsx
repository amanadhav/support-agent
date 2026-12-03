"use client";

import { ArrowDown } from "lucide-react";
import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { selectIsBusy } from "@/state/store";
import { isLive } from "@/state/turn";
import type { ConversationState } from "@/state/types";

import { TurnView } from "./turn-view";
import { useChat } from "./store-context";

/** How close to the end still counts as "at the bottom", in pixels. */
const BOTTOM_TOLERANCE = 48;

/** What a screen reader hears: the state while a reply streams, the full reply once, never each token. */
export function announcement(conversation: ConversationState): string {
  const last = conversation.turns.at(-1);
  if (!last) {
    return "";
  }
  if (isLive(last)) {
    return "Assistant is replying.";
  }
  if (last.error) {
    return `The reply failed: ${last.error.message}`;
  }
  return last.assistant ? `Assistant replied: ${last.assistant.text}` : "";
}

export interface ConversationProps {
  /** Shown instead of the transcript while the conversation is empty. */
  empty: ReactNode;
}

/**
 * The transcript. It follows the newest content only while the reader is at the bottom, and
 * offers a jump control once they scroll away.
 */
export function Conversation({ empty }: ConversationProps) {
  const conversation = useChat((state) => state.conversation);
  const busy = useChat(selectIsBusy);
  const decide = useChat((state) => state.decide);
  const retry = useChat((state) => state.retry);
  const inspectTurn = useChat((state) => state.inspectTurn);

  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const [away, setAway] = useState(false);

  const jumpToLatest = useCallback((behavior: ScrollBehavior = "smooth") => {
    const element = scroller.current;
    if (element) {
      element.scrollTo({ top: element.scrollHeight, behavior });
    }
  }, []);

  const onScroll = () => {
    const element = scroller.current;
    if (!element) {
      return;
    }
    const atBottom = element.scrollHeight - element.scrollTop - element.clientHeight <= BOTTOM_TOLERANCE;
    pinned.current = atBottom;
    setAway(!atBottom);
  };

  // Runs after every change to the transcript, before paint, so a streaming reply never jumps.
  useLayoutEffect(() => {
    const element = scroller.current;
    if (element && pinned.current) {
      element.scrollTop = element.scrollHeight;
    }
  }, [conversation]);

  const empty_ = conversation.turns.length === 0;
  return (
    <div className="relative min-h-0 flex-1">
      <div
        ref={scroller}
        onScroll={onScroll}
        role="log"
        aria-label="Conversation"
        tabIndex={0}
        className="h-full overflow-y-auto overscroll-contain"
      >
        <div className="mx-auto grid w-full max-w-3xl gap-7 px-4 py-6 sm:px-6">
          {empty_
            ? empty
            : conversation.turns.map((turn) => (
                <TurnView
                  key={turn.id}
                  turn={turn}
                  pendingAction={conversation.pendingAction}
                  resolvedActions={conversation.resolvedActions}
                  busy={busy}
                  onDecide={(action, decision) => void decide(action, decision)}
                  onRetry={(turnId) => void retry(turnId)}
                  onInspect={inspectTurn}
                />
              ))}
        </div>
      </div>
      {away ? (
        <Button
          variant="secondary"
          className="absolute bottom-3 left-1/2 -translate-x-1/2 animate-pop rounded-full shadow-pop"
          onClick={() => jumpToLatest()}
        >
          <ArrowDown aria-hidden />
          Jump to latest
        </Button>
      ) : null}
      <p aria-live="polite" aria-atomic="true" className="sr-only" data-testid="live-region">
        {announcement(conversation)}
      </p>
    </div>
  );
}
