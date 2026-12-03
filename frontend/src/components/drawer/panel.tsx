import type { ReactNode } from "react";

import { cn } from "@/lib/cn";

/** Shown when a tab has nothing for the inspected turn. */
export function EmptyPanel({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-lg border border-dashed border-line-strong px-3 py-4 text-xs text-fg-subtle">{children}</p>
  );
}

export function KeyValues({ rows, className }: { rows: [string, ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs", className)}>
      {rows.map(([key, value]) => (
        <div key={key} className="contents">
          <dt className="text-fg-subtle">{key}</dt>
          <dd className="min-w-0 text-fg tabular [overflow-wrap:anywhere]">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
