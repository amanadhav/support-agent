"use client";

import { ChevronRight, Wrench } from "lucide-react";
import { useId, useState } from "react";

import { CodeBlock } from "@/components/ui/code-block";
import { StatusIcon } from "@/components/ui/status-icon";
import { cn } from "@/lib/cn";
import { formatDuration, humanize } from "@/lib/format";
import type { ToolView } from "@/state/types";

/** One tool call: live progress while it runs, then status, attempts, duration, and payloads. */
export function ToolCard({ tool }: { tool: ToolView }) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const running = tool.status === "running";
  const latest = tool.progress.at(-1);
  const percent = tool.pct === null ? null : Math.round(tool.pct * 100);
  return (
    <div className="rounded-lg border border-line bg-surface" data-testid="tool-card" data-status={tool.status}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left"
      >
        <ChevronRight
          aria-hidden
          className={cn("size-3.5 shrink-0 text-fg-subtle transition-transform", open && "rotate-90")}
        />
        <Wrench aria-hidden className="size-3.5 shrink-0 text-fg-subtle" />
        <span className="min-w-0 flex-1 truncate font-mono text-xs font-medium">{tool.name}</span>
        {tool.attempts > 1 ? (
          <span className="text-2xs text-warning tabular">{tool.attempts} attempts</span>
        ) : null}
        <span className="text-2xs text-fg-subtle tabular">{running ? "" : formatDuration(tool.latencyMs)}</span>
        <StatusIcon status={tool.status} />
      </button>
      {running && latest ? (
        <div className="px-2.5 pb-2 pl-9">
          <p className="text-xs text-fg-muted">
            {latest.message}
            {percent === null ? "" : ` (${percent}%)`}
          </p>
          <div
            className="mt-1.5 h-0.5 overflow-hidden rounded-full bg-line"
            role="progressbar"
            aria-label={`${tool.name} progress`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent ?? undefined}
          >
            <div
              className={cn("h-full rounded-full bg-accent", percent === null && "w-1/3 animate-sweep")}
              style={percent === null ? undefined : { width: `${percent}%` }}
            />
          </div>
        </div>
      ) : null}
      {!running && tool.status !== "ok" && tool.error ? (
        <p className="px-2.5 pb-2 pl-9 text-xs text-danger">
          {humanize(tool.status)}: {tool.error.message}
        </p>
      ) : null}
      {open ? (
        <div id={panelId} className="grid gap-2 border-t border-line px-2.5 pb-2.5">
          <CodeBlock label="Input" value={tool.input} />
          {tool.output ? <CodeBlock label="Output" value={tool.output} /> : null}
          {tool.error ? <CodeBlock label="Error" value={tool.error} /> : null}
        </div>
      ) : null}
    </div>
  );
}
