import { Check, CircleDashed, LoaderCircle, Minus, X } from "lucide-react";

import { cn } from "@/lib/cn";
import { humanize } from "@/lib/format";

const SIZE = "size-3.5 shrink-0";

/**
 * The state of a step or a tool call as an icon with a text alternative, so the state is
 * never carried by colour alone. Statuses this build does not know render generically.
 */
export function StatusIcon({ status, className }: { status: string; className?: string }) {
  const label = humanize(status);
  switch (status) {
    case "running":
      return (
        <LoaderCircle
          role="img"
          aria-label={label}
          className={cn(SIZE, "animate-spin text-accent-text", className)}
        />
      );
    case "done":
    case "ok":
    case "needs_confirmation":
      return <Check role="img" aria-label={label} className={cn(SIZE, "text-success", className)} />;
    case "error":
    case "denied":
      return <X role="img" aria-label={label} className={cn(SIZE, "text-danger", className)} />;
    case "skipped":
    case "cancelled":
      return <Minus role="img" aria-label={label} className={cn(SIZE, "text-fg-subtle", className)} />;
    default:
      return (
        <CircleDashed role="img" aria-label={label} className={cn(SIZE, "text-fg-subtle", className)} />
      );
  }
}
