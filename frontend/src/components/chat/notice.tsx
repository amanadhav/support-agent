import { AlertTriangle, Info, ShieldAlert } from "lucide-react";

import { cn } from "@/lib/cn";
import type { Notice as NoticeView } from "@/state/types";

const TONES = {
  info: { icon: Info, box: "border-line bg-sunken", color: "text-fg-muted" },
  warning: { icon: AlertTriangle, box: "border-warning/30 bg-warning-soft", color: "text-warning" },
  danger: { icon: ShieldAlert, box: "border-danger/30 bg-danger-soft", color: "text-danger" },
} as const;

/** An inline note about a fallback or a guardrail outcome. */
export function Notice({ notice }: { notice: NoticeView }) {
  const tone = TONES[notice.tone];
  const Icon = tone.icon;
  return (
    <div
      role="note"
      data-source={notice.source}
      className={cn("flex items-start gap-2.5 rounded-lg border px-3 py-2.5", tone.box)}
    >
      <Icon aria-hidden className={cn("mt-0.5 size-4 shrink-0", tone.color)} />
      <div className="min-w-0">
        <p className="text-sm font-medium text-fg">{notice.title}</p>
        <p className="text-xs leading-5 text-fg-muted">{notice.detail}</p>
      </div>
    </div>
  );
}
