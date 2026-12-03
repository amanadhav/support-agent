import { ShieldQuestion } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { PendingAction } from "@/contract/protocol";
import { humanize, prettyJson } from "@/lib/format";
import type { ActionResultView } from "@/state/types";

export interface ConfirmationCardProps {
  action: PendingAction;
  /** How the proposal ended, once it did. */
  resolution: ActionResultView | undefined;
  /** True while this proposal is the one the session is waiting on. */
  active: boolean;
  disabled: boolean;
  onDecide: (decision: "confirm" | "cancel") => void;
}

const RESOLUTION_TONE = { executed: "success", cancelled: "neutral", failed: "danger", expired: "warning" } as const;

/** An action the agent wants to take, held until the customer confirms or cancels it. */
export function ConfirmationCard({ action, resolution, active, disabled, onDecide }: ConfirmationCardProps) {
  const params = Object.entries(action.params);
  return (
    <section
      aria-label={`Confirm ${humanize(action.action)}`}
      className="animate-enter rounded-xl border border-accent/40 bg-surface p-4 shadow-pop"
    >
      <div className="flex items-start gap-3">
        <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent-text">
          <ShieldQuestion aria-hidden className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">{humanize(action.action)}</h3>
            {resolution ? (
              <Badge tone={RESOLUTION_TONE[resolution.status]}>{humanize(resolution.status)}</Badge>
            ) : (
              <Badge tone="accent">Needs your confirmation</Badge>
            )}
          </div>
          <p className="mt-1 text-sm leading-5 text-fg-muted">{action.summary}</p>
          {params.length > 0 ? (
            <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
              {params.map(([key, value]) => (
                <div key={key} className="contents">
                  <dt className="text-fg-subtle">{humanize(key)}</dt>
                  <dd className="min-w-0 font-mono break-words text-fg">
                    {typeof value === "string" || typeof value === "number" ? String(value) : prettyJson(value)}
                  </dd>
                </div>
              ))}
            </dl>
          ) : null}
          {active && !resolution ? (
            <div className="mt-4 flex gap-2">
              <Button variant="primary" disabled={disabled} onClick={() => onDecide("confirm")}>
                Confirm
              </Button>
              <Button disabled={disabled} onClick={() => onDecide("cancel")}>
                Cancel
              </Button>
            </div>
          ) : null}
        </div>
      </div>
    </section>
  );
}
