import { formatCompact, formatCount, formatDuration, formatUsd } from "@/lib/format";
import type { SessionTotals } from "@/contract/protocol";

/** Average latency per turn, or null before the first turn. */
export function averageLatency(totals: SessionTotals): number | null {
  return totals.turns === 0 ? null : totals.total_latency_ms / totals.turns;
}

/** The session at a glance: turns, tokens, cache reads, estimated cost, average latency. */
export function SessionTotalsGrid({ totals }: { totals: SessionTotals }) {
  const stats: [string, string][] = [
    ["Turns", formatCount(totals.turns)],
    ["Tokens in", formatCompact(totals.input_tokens)],
    ["Tokens out", formatCompact(totals.output_tokens)],
    ["Cache reads", formatCompact(totals.cache_read_tokens)],
    ["Est. cost", formatUsd(totals.cost_usd)],
    ["Avg latency", formatDuration(averageLatency(totals))],
  ];
  return (
    <dl aria-label="Session totals" className="grid grid-cols-3 gap-px overflow-hidden rounded-lg border border-line bg-line">
      {stats.map(([label, value]) => (
        <div key={label} className="bg-surface px-2.5 py-2">
          <dt className="text-2xs text-fg-subtle">{label}</dt>
          <dd className="text-sm font-semibold tabular">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
