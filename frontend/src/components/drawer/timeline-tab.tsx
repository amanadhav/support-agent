import { StatusIcon } from "@/components/ui/status-icon";
import { cn } from "@/lib/cn";
import { formatDuration, humanize } from "@/lib/format";

import type { Inspection } from "./inspection";
import { EmptyPanel } from "./panel";

const BAR_TONE: Record<string, string> = {
  error: "bg-danger",
  skipped: "bg-line-strong",
  running: "bg-accent/60",
};

/** A waterfall of the turn's spans: where each one started and how long it ran. */
export function TimelineTab({ inspection }: { inspection: Inspection }) {
  const { spans, totals } = inspection;
  if (spans.length === 0) {
    return <EmptyPanel>No steps recorded for this turn yet.</EmptyPanel>;
  }
  const end = Math.max(totals?.latency_ms ?? 0, ...spans.map((span) => span.start_ms + (span.latency_ms ?? 0)), 1);
  return (
    <ol aria-label="Span waterfall" className="grid gap-2.5">
      {spans.map((span) => {
        const left = (span.start_ms / end) * 100;
        const width = Math.max(((span.latency_ms ?? 0) / end) * 100, 0.8);
        return (
          <li key={span.span_id} data-testid="span-row">
            <div className="flex items-center gap-2">
              <StatusIcon status={span.status} />
              <span className="min-w-0 flex-1 truncate text-xs">{span.label}</span>
              <span className="text-2xs text-fg-subtle tabular">{humanize(span.kind)}</span>
            </div>
            <div
              className="relative mt-1 h-2 rounded-full bg-sunken"
              role="img"
              aria-label={`Starts at ${formatDuration(span.start_ms)}, lasts ${formatDuration(span.latency_ms)}`}
            >
              <div
                className={cn("absolute inset-y-0 rounded-full", BAR_TONE[span.status] ?? "bg-accent")}
                style={{ left: `${Math.min(left, 100 - width)}%`, width: `${width}%` }}
              />
            </div>
            <p className="mt-0.5 flex justify-between text-2xs text-fg-subtle tabular">
              <span>+{formatDuration(span.start_ms)}</span>
              <span>{formatDuration(span.latency_ms)}</span>
            </p>
            {span.detail ? <p className="text-2xs text-fg-subtle">{span.detail}</p> : null}
          </li>
        );
      })}
    </ol>
  );
}
