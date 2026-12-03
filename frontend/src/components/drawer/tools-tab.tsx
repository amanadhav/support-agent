import { Badge, type BadgeTone } from "@/components/ui/badge";
import { CodeBlock } from "@/components/ui/code-block";
import type { ToolCallRecord } from "@/contract/protocol";
import { formatDuration, humanize } from "@/lib/format";

import type { Inspection } from "./inspection";
import { EmptyPanel, KeyValues } from "./panel";

const STATUS_TONE: Record<ToolCallRecord["status"], BadgeTone> = {
  ok: "success",
  error: "danger",
  denied: "danger",
  needs_confirmation: "accent",
};

/** Every tool call of the turn with its redacted input and output. */
export function ToolsTab({ inspection }: { inspection: Inspection }) {
  if (inspection.toolCalls.length === 0) {
    return <EmptyPanel>No tools were called in this turn.</EmptyPanel>;
  }
  return (
    <ul className="grid gap-3">
      {inspection.toolCalls.map((call) => {
        const rows: [string, string][] = [
          ["Attempts", String(call.attempts)],
          ["Started at", `+${formatDuration(call.start_ms)}`],
          ["Duration", formatDuration(call.latency_ms)],
        ];
        if (call.error) {
          rows.push(["Error", `${call.error.code}: ${call.error.message}`]);
        }
        return (
          <li
            key={call.call_id}
            data-testid="tool-record"
            className="grid gap-2 rounded-lg border border-line bg-surface p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs font-medium">{call.name}</span>
              <Badge tone={STATUS_TONE[call.status]}>{humanize(call.status)}</Badge>
            </div>
            <KeyValues rows={rows} />
            <CodeBlock label={`${call.name} input`} value={call.input} />
            {call.output ? <CodeBlock label={`${call.name} output`} value={call.output} /> : null}
          </li>
        );
      })}
    </ul>
  );
}
