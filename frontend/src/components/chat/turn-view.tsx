"use client";

import { Activity, CircleAlert, Mic, RotateCcw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { PendingAction } from "@/contract/protocol";
import { cn } from "@/lib/cn";
import { formatClock } from "@/lib/format";
import { isLive } from "@/state/turn";
import type { ActionResultView, TurnView as TurnState } from "@/state/types";

import { ConfirmationCard } from "./confirmation-card";
import { Markdown } from "./markdown";
import { Notice } from "./notice";
import { ReceiptCard } from "./receipt-card";
import { StepTimeline } from "./step-timeline";
import { TicketCard } from "./ticket-card";

/** Marks a message that was spoken: the transcript is shared with typed chat, so the channel shows. */
function VoiceMark({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-1", className)} data-testid="voice-indicator">
      <Mic aria-hidden className="size-3" />
      <span className="sr-only">Voice message</span>
    </span>
  );
}

export interface TurnViewProps {
  turn: TurnState;
  pendingAction: PendingAction | null;
  resolvedActions: Record<string, ActionResultView>;
  /** A request is in flight: decisions and retries wait for it. */
  busy: boolean;
  onDecide: (action: PendingAction, decision: "confirm" | "cancel") => void;
  onRetry: (turnId: string) => void;
  onInspect: (turnId: string) => void;
}

/** One exchange: the customer's message, the agent's work, and everything it produced. */
export function TurnView({ turn, pendingAction, resolvedActions, busy, onDecide, onRetry, onInspect }: TurnViewProps) {
  const live = isLive(turn);
  const assistant = turn.assistant;
  const voiceTurn = turn.channel === "voice";
  return (
    <article aria-label="Exchange" className="grid gap-3" data-phase={turn.phase}>
      <div className="flex justify-end">
        <div className="max-w-[85%] rounded-2xl rounded-br-md bg-accent px-3.5 py-2 text-md text-accent-fg">
          <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{turn.user.text}</p>
          {turn.user.createdAt || voiceTurn ? (
            <p className="mt-0.5 flex items-center justify-end gap-1 text-2xs opacity-80">
              {voiceTurn ? <VoiceMark /> : null}
              {turn.user.createdAt ? formatClock(turn.user.createdAt) : null}
            </p>
          ) : null}
        </div>
      </div>

      <StepTimeline turn={turn} />

      {assistant ? (
        <div
          data-testid="assistant-message"
          data-interrupted={assistant.interrupted}
          className={cn(
            "max-w-[92%] rounded-2xl rounded-bl-md border bg-surface px-4 py-3",
            assistant.interrupted ? "border-dashed border-line-strong" : "border-line",
          )}
        >
          {assistant.text !== "" || !assistant.interrupted ? (
            <div className="reply" data-streaming={assistant.streaming || undefined}>
              <Markdown text={assistant.text} citations={assistant.citations} hits={turn.retrieval?.hits} />
            </div>
          ) : null}
          {assistant.interrupted || voiceTurn ? (
            <p className="mt-2 flex items-center gap-2">
              {voiceTurn ? <VoiceMark className="text-fg-subtle" /> : null}
              {assistant.interrupted ? (
                <Badge tone="warning">
                  {assistant.text === "" ? "Stopped before the reply started" : "Stopped before finishing"}
                </Badge>
              ) : null}
            </p>
          ) : null}
        </div>
      ) : null}

      {turn.proposals.map((action) => (
        <ConfirmationCard
          key={action.action_id}
          action={action}
          resolution={resolvedActions[action.action_id]}
          active={pendingAction?.action_id === action.action_id}
          disabled={busy}
          onDecide={(decision) => onDecide(action, decision)}
        />
      ))}
      {turn.actionResults.map((result) => (
        <ReceiptCard key={result.actionId} result={result} />
      ))}
      {turn.tickets.map((ticket) => (
        <TicketCard key={ticket.ticket_id} ticket={ticket} />
      ))}
      {turn.notices.map((notice) => (
        <Notice key={notice.id} notice={notice} />
      ))}

      {turn.error ? (
        <div role="alert" className="flex items-start gap-2.5 rounded-lg border border-danger/30 bg-danger-soft px-3 py-2.5">
          <CircleAlert aria-hidden className="mt-0.5 size-4 shrink-0 text-danger" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium text-fg">The reply could not be completed</p>
            <p className="text-xs leading-5 text-fg-muted">{turn.error.message}</p>
          </div>
          {turn.error.retryable ? (
            <Button size="sm" disabled={busy} onClick={() => onRetry(turn.id)}>
              <RotateCcw aria-hidden />
              Retry
            </Button>
          ) : null}
        </div>
      ) : null}

      {!live && turn.acknowledged ? (
        <div>
          <Button variant="ghost" size="sm" className="-ml-2 text-fg-subtle" onClick={() => onInspect(turn.id)}>
            <Activity aria-hidden />
            Inspect trace
          </Button>
        </div>
      ) : null}
    </article>
  );
}
