import { Badge, type BadgeTone } from "@/components/ui/badge";
import type { ConfidenceBand, RetrievalResult } from "@/contract/protocol";
import { cn } from "@/lib/cn";
import { formatDuration, formatScore, humanize } from "@/lib/format";

import type { Inspection } from "./inspection";
import { EmptyPanel, KeyValues } from "./panel";

const BAND_TONE: Record<ConfidenceBand, BadgeTone> = { high: "success", medium: "warning", low: "danger" };

function percent(value: number): string {
  return `${Math.min(Math.max(value, 0), 1) * 100}%`;
}

/** A score against the two confidence thresholds: the light tick is the low one, the dark tick the high one. */
function ScoreBar({ score, confidence }: { score: number; confidence: RetrievalResult["confidence"] }) {
  const band: ConfidenceBand =
    score >= confidence.high_threshold ? "high" : score >= confidence.low_threshold ? "medium" : "low";
  return (
    <div
      className="relative h-2 rounded-full bg-sunken"
      role="meter"
      aria-label="Score"
      aria-valuemin={0}
      aria-valuemax={1}
      aria-valuenow={score}
      aria-valuetext={`${formatScore(score)}, ${band} band`}
    >
      <div
        className={cn(
          "h-full rounded-full",
          band === "high" ? "bg-success" : band === "medium" ? "bg-warning" : "bg-danger",
        )}
        style={{ width: percent(score) }}
      />
      <span
        aria-hidden
        title={`Low threshold ${formatScore(confidence.low_threshold)}`}
        className="absolute -top-0.5 -bottom-0.5 w-px bg-fg-subtle"
        style={{ left: percent(confidence.low_threshold) }}
      />
      <span
        aria-hidden
        title={`High threshold ${formatScore(confidence.high_threshold)}`}
        className="absolute -top-0.5 -bottom-0.5 w-px bg-fg"
        style={{ left: percent(confidence.high_threshold) }}
      />
    </div>
  );
}

/** What retrieval found for the question, and how the confidence gate read it. */
export function RetrievalTab({ inspection }: { inspection: Inspection }) {
  const { retrieval } = inspection;
  if (!retrieval) {
    return <EmptyPanel>This turn did not use retrieval.</EmptyPanel>;
  }
  const { confidence } = retrieval;
  return (
    <div className="grid gap-4">
      <KeyValues
        rows={[
          ["Query", retrieval.query],
          ["Strategy", retrieval.strategy],
          ["Tier filter", retrieval.tier_filter ?? "none"],
          ["Latency", formatDuration(retrieval.latency_ms)],
        ]}
      />
      <div className="rounded-lg border border-line bg-surface p-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-fg-subtle">Confidence</span>
          <Badge tone={BAND_TONE[confidence.band]}>{humanize(confidence.band)}</Badge>
          <span className="text-xs tabular">{formatScore(confidence.score)}</span>
        </div>
        {confidence.reason ? <p className="mt-1.5 text-xs leading-5 text-fg-muted">{confidence.reason}</p> : null}
        <p className="mt-1.5 text-2xs text-fg-subtle tabular">
          Thresholds: low {formatScore(confidence.low_threshold)}, high {formatScore(confidence.high_threshold)}
        </p>
      </div>
      {retrieval.hits.length === 0 ? (
        <EmptyPanel>No passages matched.</EmptyPanel>
      ) : (
        <ol aria-label="Retrieved passages" className="grid gap-3">
          {retrieval.hits.map((hit) => (
            <li key={hit.chunk_id} data-testid="retrieval-hit" className="grid gap-1.5">
              <div className="flex items-baseline gap-2">
                <span className="text-2xs text-fg-subtle tabular">#{hit.rank}</span>
                <span className="min-w-0 flex-1 truncate text-xs font-medium">
                  {hit.title}
                  {hit.section ? <span className="font-normal text-fg-muted">, {hit.section}</span> : null}
                </span>
                <span className="text-xs tabular">{formatScore(hit.score)}</span>
              </div>
              <ScoreBar score={hit.score} confidence={confidence} />
              <p className="line-clamp-3 text-2xs leading-4 text-fg-subtle">{hit.text}</p>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
