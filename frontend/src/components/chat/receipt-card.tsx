import { CircleCheck, CircleSlash, CircleX, Clock } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { humanize, prettyJson } from "@/lib/format";
import type { ActionResultView } from "@/state/types";

const STATUS = {
  executed: { icon: CircleCheck, tone: "success", color: "text-success" },
  cancelled: { icon: CircleSlash, tone: "neutral", color: "text-fg-subtle" },
  failed: { icon: CircleX, tone: "danger", color: "text-danger" },
  expired: { icon: Clock, tone: "warning", color: "text-warning" },
} as const;

/** The outcome of an action: a receipt when it ran, a short message when it did not. */
export function ReceiptCard({ result }: { result: ActionResultView }) {
  const status = STATUS[result.status];
  const Icon = status.icon;
  const rows = result.receipt ? Object.entries(result.receipt) : [];
  return (
    <section
      aria-label={`${humanize(result.action)} ${result.status}`}
      className="animate-enter rounded-xl border border-line bg-surface p-4"
    >
      <div className="flex items-center gap-2">
        <Icon aria-hidden className={`size-4 ${status.color}`} />
        <h3 className="text-sm font-semibold">{humanize(result.action)}</h3>
        <Badge tone={status.tone}>{humanize(result.status)}</Badge>
      </div>
      {result.message ? <p className="mt-1.5 text-sm text-fg-muted">{result.message}</p> : null}
      {rows.length > 0 ? (
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 border-t border-dashed border-line-strong pt-3 text-xs">
          {rows.map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-fg-subtle">{humanize(key)}</dt>
              <dd className="min-w-0 font-mono break-words text-fg tabular">
                {typeof value === "string" || typeof value === "number" || typeof value === "boolean"
                  ? String(value)
                  : prettyJson(value)}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
    </section>
  );
}
