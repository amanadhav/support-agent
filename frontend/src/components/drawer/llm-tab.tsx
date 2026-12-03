import { Badge } from "@/components/ui/badge";
import { formatCount, formatDuration, formatUsd, humanize } from "@/lib/format";

import type { Inspection } from "./inspection";
import { EmptyPanel, KeyValues } from "./panel";

type Row = [string, string];

/** One card per model call: who answered, how fast, how many tokens, what it cost. */
export function LlmTab({ inspection }: { inspection: Inspection }) {
  if (inspection.llmCalls.length === 0) {
    return <EmptyPanel>No model calls recorded for this turn.</EmptyPanel>;
  }
  return (
    <ul className="grid gap-3">
      {inspection.llmCalls.map((call) => {
        const rows: Row[] = [
          ["Model", `${call.provider} / ${call.model}`],
          ["Attempts", formatCount(call.attempts)],
          ["Time to first token", formatDuration(call.ttft_ms)],
          ["Latency", formatDuration(call.latency_ms)],
          ["Tokens in / out", `${formatCount(call.usage.input_tokens)} / ${formatCount(call.usage.output_tokens)}`],
          [
            "Cache read / write",
            `${formatCount(call.usage.cache_read_tokens)} / ${formatCount(call.usage.cache_write_tokens)}`,
          ],
          ["Cost", formatUsd(call.cost_usd)],
        ];
        if (call.stop_reason) {
          rows.push(["Stop reason", call.stop_reason]);
        }
        if (call.error_kind) {
          rows.push(["Error", humanize(call.error_kind)]);
        }
        return (
          <li key={call.call_id} data-testid="llm-call" className="rounded-lg border border-line bg-surface p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium">{humanize(call.purpose)}</span>
              <Badge tone={call.status === "ok" ? "success" : "danger"}>{call.status === "ok" ? "OK" : "Error"}</Badge>
              {call.fallback_from ? <Badge tone="warning">Fallback from {call.fallback_from}</Badge> : null}
            </div>
            <KeyValues className="mt-2" rows={rows} />
          </li>
        );
      })}
    </ul>
  );
}
