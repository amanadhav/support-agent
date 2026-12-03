"use client";

import { ChevronRight } from "lucide-react";
import { useId, useState } from "react";

import { StatusIcon } from "@/components/ui/status-icon";
import { cn } from "@/lib/cn";
import { formatDuration, pluralize } from "@/lib/format";
import { isLive } from "@/state/turn";
import type { StepView, TurnView } from "@/state/types";

import { ToolCard } from "./tool-card";

/** "4 steps, 1 tool call, 2.41 s" or the live state of the step that is running. */
export function summarizeSteps(turn: TurnView): string {
  const running = turn.steps.find((step) => step.status === "running");
  if (isLive(turn)) {
    return running ? `${running.label}...` : "Working...";
  }
  const parts = [pluralize(turn.steps.length, "step")];
  const toolCount = Object.keys(turn.tools).length;
  if (toolCount > 0) {
    parts.push(pluralize(toolCount, "tool call"));
  }
  if (turn.totals) {
    parts.push(formatDuration(turn.totals.latency_ms));
  }
  return parts.join(", ");
}

function Step({ step, turn }: { step: StepView; turn: TurnView }) {
  const tool = step.callId === null ? undefined : turn.tools[step.callId];
  return (
    <li className="relative pb-2.5 pl-6 last:pb-0" data-status={step.status}>
      <span className="absolute top-0.5 left-0">
        <StatusIcon status={step.status} />
      </span>
      <div className="flex items-baseline gap-2">
        <span className={cn("min-w-0 flex-1 text-xs", step.status === "skipped" ? "text-fg-subtle" : "text-fg")}>
          {step.label}
        </span>
        <span className="text-2xs text-fg-subtle tabular">{step.latencyMs === null ? "" : formatDuration(step.latencyMs)}</span>
      </div>
      {step.detail ? <p className="text-2xs text-fg-subtle">{step.detail}</p> : null}
      {tool ? (
        <div className="mt-1.5">
          <ToolCard tool={tool} />
        </div>
      ) : null}
    </li>
  );
}

/**
 * The steps behind one reply. It stays open while the turn runs and folds into a one-line
 * summary when the turn ends. The reader can still open or close it by hand.
 */
export function StepTimeline({ turn }: { turn: TurnView }) {
  const [override, setOverride] = useState<boolean | null>(null);
  const panelId = useId();
  const live = isLive(turn);
  const open = override ?? live;
  if (turn.steps.length === 0 && !live) {
    return null;
  }
  return (
    <div className="rounded-xl border border-line bg-sunken/60" data-testid="step-timeline" data-open={open}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOverride(!open)}
        className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left"
      >
        <ChevronRight
          aria-hidden
          className={cn("size-3.5 shrink-0 text-fg-subtle transition-transform", open && "rotate-90")}
        />
        <span className="text-2xs font-medium tracking-wide text-fg-subtle uppercase">Steps</span>
        <span className={cn("min-w-0 flex-1 truncate text-xs text-fg-muted", live && "text-accent-text")}>
          {summarizeSteps(turn)}
        </span>
      </button>
      {open ? (
        <ol id={panelId} aria-label="Agent steps" className="border-t border-line px-3 py-3">
          {turn.steps.map((step) => (
            <Step key={step.id} step={step} turn={turn} />
          ))}
        </ol>
      ) : null}
    </div>
  );
}
